"""Version 1.25.0: bank runtime identity and previous protocol variants."""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import queue
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from arcane.arcane_protocol import FrameReader, cstring, frame, status
from arcane.character_store import CharacterStore, SaveError, SaveLease
from arcane.field_catalog import FIELD_DIR, FieldCatalog
from arcane.local_world import LocalWorld
from arcane.shop_protocol import RECORD
from arcane.world_protocol import batch, character_list, creature_attack
from prepare_runtime import build_client, SOURCE
from test_local_world import APPEARANCE, creation, move_action, target_action
from test_named_npcs import place_for_npc
from test_native_menu import READY, body_request, intent_request, token_from_body
from test_native_shop import buy_wire
from test_native_sell import sell_wire
from test_rust_store import LOGIN, receive
from test_rust_world import pickup, place

ROOT = Path(__file__).resolve().parents[1]
PING = frame(b'%', b'A')
PONG = frame(b'%', b'B')
SELECT = struct.pack('<IB', 0x21b, 0)


class TCPComparisonStore(CharacterStore):
    """Test-only SQL snapshot, preserving the independent Python/native wire oracle.

    v21's item validator deliberately rejects movable starter clothes and the
    later undyed palette. Current-format validation belongs to the Rust store
    tests; this reader only exposes the actual persisted rows to comparisons.
    It neither repairs rows nor calls Rust to construct expected wire bytes.
    """
    @staticmethod
    def _items(db, owner):
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version < 15:
            return CharacterStore._items(db, owner)
        if version not in (15, 16, 17, 18, 19, 20, 21, 22, 23):
            raise ValueError('Unsupported TCP comparison snapshot version')
        return [dict(row) for row in db.execute(
            'SELECT * FROM items WHERE owner_id=? ORDER BY container,slot', (owner,))]


def chat(text):
    return struct.pack('<I', 0x320) + cstring(text)


def split_frames(blobs):
    return [frame(marker, body) for marker, body in FrameReader().feed(b''.join(blobs))]


def expected_selection(store):
    """v21 preview with saved PP applied by the original x86 reader/writer."""
    characters=store.list()
    with store.connect() as db:
        version=db.execute('PRAGMA user_version').fetchone()[0]
        nutrition=dict(db.execute('SELECT owner_id,pp FROM character_nutrition')) if version>=12 else {}
    if not nutrition:return character_list(characters)
    sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
    from probe_skill_integration import SkillCodec
    from arcane.world_protocol import serialize_player
    slots={c['slot']:c for c in characters}
    payload=bytearray(struct.pack('<IH',0x1201,5)+b'\x01'*5)
    for slot in range(5):
        c=slots.get(slot);payload.extend(struct.pack('<I',bool(c)))
        if c:
            codec=SkillCodec();codec.construct();codec.read_into(serialize_player(c,preview=True))
            codec.put(codec.actor+0x44fc,nutrition[c['id']])
            payload.extend(b'\0'+cstring('')+codec.write_actor())
    return frame(b'#',bytes(payload)+b'\0')


class RustServerTests(unittest.TestCase):
    def test_vitals_ready_travel_reconnect_and_legacy_client_over_tcp(self):
        from test_creature_vitals import packets
        with self.server(level=11):
            self.assertTrue(self.ready['client_features']['vitals'])
            with self.connection() as sock:
                first=packets(self.enter(sock))
                self.assertEqual(len(first),1)
                self.assertEqual(sorted((hp,kind) for _,hp,kind in first[0]['rows']),[(32,209),(40,205),(40,205)])
                saved=self.snapshot()
                again=packets(self.exchange(sock,READY,fragmented=True))[0]
                self.assertGreater(again['epoch'],first[0]['epoch'])
                self.assertEqual(self.snapshot(),saved)
                self.assertEqual(packets(self.exchange(sock,chat('travel OLD'))),[])
                dungeon=packets(self.exchange(sock,READY,fragmented=True))[0]
                self.assertEqual(len(dungeon['rows']),19)
                self.assertGreater(dungeon['epoch'],again['epoch'])
                self.assertEqual(sorted(hp for _,hp,_ in dungeon['rows']),[120]*12+[140]*6+[780])
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(4096): pass
            with self.connection() as sock:
                new=packets(self.enter(sock))[0]
                self.assertNotEqual(new['session'],dungeon['session'])
                self.assertEqual(new['epoch'],1)
                self.assertEqual(new['rows'],dungeon['rows'])
        with self.server(level=10):
            self.assertNotIn('vitals',self.ready['client_features'])
            with self.connection() as sock:
                self.assertEqual(packets(self.enter(sock)),[])

    def test_original_control_notifications_are_quiet_and_do_not_mutate_world(self):
        from test_native_dialogue_patch import DialogueInputFixture
        f=DialogueInputFixture(open_menu=False);c=f.c
        c.call(0x446b60,0x58cc88)
        c.call(0x44b800,0x58cc88,[0])
        c.put(f.player+0x45e4,0)
        for mask in (0x40,0x80,0x400000,0x80000):
            c.call(0x4787d0,f.player,[mask])
        c.call(0x478810,f.player,[0x40])
        expected=[struct.pack('<I',0x249),struct.pack('<II',0x335,0)]
        expected += [struct.pack('<II',0x24b,m) for m in
                     (0x40,0xc0,0x4000c0,0x4800c0,0x480080)]
        self.assertEqual(f.outbound,expected)
        with self.server(level=10),self.connection() as sock:
            self.enter(sock);before=self.snapshot()
            self.assertEqual(self.exchange(sock,*f.outbound,*f.outbound,fragmented=True),[])
            self.assertEqual(self.snapshot(),before)
            # Do not silently claim support for an unexplained nonzero0335.
            replies=self.exchange(sock,struct.pack('<II',0x335,1))
            self.assertIn(b'0335',b''.join(replies))
            self.assertEqual(self.snapshot(),before)

    def test_control_notification_malformed_frames_disconnect_without_save_changes(self):
        good=(struct.pack('<IB',0x23a,0),struct.pack('<I',0x249),
              struct.pack('<II',0x24b,0x4000c0),struct.pack('<II',0x335,0),
              struct.pack('<IBI',0x229,0,100000123),
              struct.pack('<5IB',0x224,100000123,0x7fffffff,1000001,1000002,0))
        bad=[p[:-1] for p in good]+[p+b'\0' for p in good]+[
            struct.pack('<IB',0x23a,1),struct.pack('<IBI',0x229,1,100000123)]
        with self.server(level=10):
            for payload in bad:
                with self.subTest(payload=payload.hex()),self.connection() as sock:
                    self.enter(sock);before=self.snapshot()
                    sock.sendall(frame(b'#',payload))
                    self.assertEqual(sock.recv(1),b'')
                    self.assertEqual(self.snapshot(),before)

    def test_script_completion_does_not_replace_quest_intent_or_travel_ready(self):
        completed=struct.pack('<IB',0x23a,0)
        with self.server(level=10),self.connection() as sock:
            self.enter(sock)
            npc=next(n for n in self.store.ensure_npcs(self.character['id'],'K07')
                     if n['npc_key']=='K07/instructor')
            self.exchange(sock,target_action(2,npc['wire_id']))
            token=token_from_body(b''.join(self.exchange(sock,body_request('임무 수락'))))
            before=self.snapshot()
            self.exchange(sock,completed,completed)
            self.assertEqual(self.snapshot(),before)
            self.assertIsNone(self.store.quest_status(self.character['id'])[0])
            self.exchange(sock,intent_request(token))
            self.assertEqual(self.store.quest_status(self.character['id'])[0]['state'],'active')
            saved=self.snapshot()
            self.exchange(sock,completed,struct.pack('<I',0x383),completed)
            self.assertEqual(self.snapshot(),saved)
            self.exchange(sock,chat('travel L12'))
            pending=self.snapshot()
            self.assertEqual(self.exchange(sock,completed),[])
            self.assertEqual(self.snapshot(),pending)
            self.exchange(sock,READY)
            self.assertEqual(self.store.get(0)['map'],'L12')
            self.assertTrue(self.exchange(sock,completed))

    def test_script_completion_ack_clears_native_hit_gate_without_quest_commit(self):
        from test_native_dialogue_patch import DialogueInputFixture
        from arcane.world_protocol import event as native_event
        completed = struct.pack('<IB', 0x23a, 0)
        with self.server(level=10), self.connection() as sock:
            # A completion before READY must not address a not-yet-created actor.
            self.exchange(sock, SELECT)
            self.assertEqual(self.exchange(sock, completed), [])
            self.exchange(sock, READY)
            before = self.store.get(0)
            expected = batch(before['object_id'], [native_event(before['object_id'], 0x61)])
            replies = self.exchange(sock, completed, completed, fragmented=True)
            self.assertEqual(replies, [expected, expected])
            self.assertEqual(self.store.get(0), before)
            f = DialogueInputFixture(player_id=before['object_id'])
            c=f.c
            c.call(0x4c2b00,0x58dd1c,[f.player])
            # Native completion itself sets the exact latch observed in GUI;
            # event61 must clear it through the original event dispatcher.
            c.call(0x447390,0x58cc88)
            self.assertEqual(c.get(0x58173c),1)
            self.assertEqual(c.call(0x48bef0,f.ui,[f.player,180,190]),0xffffffff)
            f.dispatch(replies[0])
            self.assertEqual(c.get(0x58173c),0)
            self.assertNotEqual(c.call(0x48bef0,f.ui,[f.player,180,190]),0xffffffff)
            self.assertEqual(self.store.get(0),before)

    def seed_corpse_for_panel(self):
        # Create only a disposable encounter prerequisite. Combat input and
        # damage balance are outside this two-pane transfer regression.
        c=self.store.claim_grant(self.character['id'])
        w=LocalWorld(c,self.store,lambda _:None,lambda _:None,
                     lambda:0,wall_clock=time.time)
        w.enter();w.packet(0x370,READY)
        target=next(v for v in w.targets.values() if v['definition_id']==205)
        with self.store.connect() as db:
            db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target['wire_id'],))
        w.install_encounters(self.store.load_encounters(c['id'],'K07'))
        w.attack(target['wire_id'])
        return self.store.inspect_corpse(c['id'],w.character['revision'],target['wire_id'],w.epoch_ms())

    def test_corpse_stock_palette_matches_original_saved_item_reader(self):
        from test_corpse_loot import CorpsePanelFixture
        from arcane.world_protocol import event, serialize_player
        from native_codec import NativeCodec, OBJ
        corpse=self.seed_corpse_for_panel();oid=corpse['loot_wire_id']
        with self.server(level=10),self.connection() as sock:
            self.enter(sock)
            replies=self.exchange(sock,struct.pack('<II',0x32c,corpse['wire_id']))
            f=CorpsePanelFixture(self.character['object_id'],corpse['wire_id'],oid)
            # Use the real server stock frame, not the frozen color-zero fixture.
            for wire in replies:f.feed(wire)
            f.item=f.c.get(f.corpse_bag)
            import shop_refresh_probe as original
            native=bytearray(original.stock_wire(oid,135,1,color=255))
            struct.pack_into('<I',native,1,corpse['wire_id'])
            self.assertIn(batch(self.character['object_id'],[event(corpse['wire_id'],0x46,native[1:])]),replies)
            self.assertEqual(f.c.uc.mem_read(f.item+0x9e,1),b'\xff')
            for wire in self.exchange(sock,f.pick()):f.feed(wire)
            for wire in self.exchange(sock,f.drop()):f.feed(wire)
            saved=self.store.get(0)
            d=NativeCodec();d.read_player(serialize_player(saved))
            rows=[d.get(d.get(OBJ+0x40c8)+4*i) for i in range(42)]
            p=next(p for p in rows if p and d.get(p+0x48)==oid)
            self.assertEqual(f.c.uc.mem_read(f.item+0x9e,1),d.uc.mem_read(p+0x9e,1))
            self.assertEqual(sum(i['wire_id']==oid for i in saved['items']),1)

    def test_all_supported_corpse_stock_palettes_match_original_writer(self):
        from test_corpse_loot import CorpsePanelFixture
        from arcane.world_protocol import event
        corpse=self.seed_corpse_for_panel();oid=corpse['loot_wire_id']
        with self.server(level=10):
            for creature,definition in ((205,135),(161,2031),(150,2033),(181,2054)):
                with self.subTest(definition=definition):
                    # Synthetic per-species corpse prerequisite, temporary DB
                    # only. Death/placement are covered by campaign tests.
                    with self.store.connect() as db:
                        db.execute('UPDATE corpses SET definition_id=? WHERE wire_id=?',
                                   (creature,corpse['wire_id']))
                        db.execute('UPDATE kill_claims SET drop_definition=? WHERE defeated_wire_id=?',
                                   (definition,corpse['wire_id']))
                    with self.connection() as sock:
                        self.enter(sock)
                        replies=self.exchange(sock,struct.pack('<II',0x32c,corpse['wire_id']))
                        f=CorpsePanelFixture(self.character['object_id'],corpse['wire_id'],oid)
                        import shop_refresh_probe as original
                        for wire in replies:f.feed(wire)
                        item=f.c.get(f.corpse_bag)
                        self.assertEqual(f.c.get(item+0x48),oid)
                        self.assertEqual(bytes(f.c.uc.mem_read(item+0x9e,1)),b'\xff')
                        native=bytearray(original.stock_wire(oid,definition,1,color=255))
                        struct.pack_into('<I',native,1,corpse['wire_id'])
                        self.assertIn(batch(self.character['object_id'],[
                            event(corpse['wire_id'],0x46,native[1:])]),replies)
                        sock.shutdown(socket.SHUT_WR)
                        while sock.recv(4096):pass

    def test_two_pane_corpse_transfer_native_wire_commit_replay_reconnect(self):
        from test_corpse_loot import CorpsePanelFixture
        corpse=self.seed_corpse_for_panel();oid=corpse['loot_wire_id']
        with self.server(level=10):
            with self.connection() as sock:
                self.enter(sock)
                self.exchange(sock,struct.pack('<II',0x32c,corpse['wire_id']))
                f=CorpsePanelFixture(self.character['object_id'],corpse['wire_id'],oid)
                for wire in self.exchange(sock,f.pick()):f.feed(wire)
                request=f.drop();before=self.store.get(0)['revision']
                replies=self.exchange(sock,request,fragmented=True)
                saved=self.store.get(0);rows=[i for i in saved['items'] if i['wire_id']==oid]
                self.assertEqual(len(rows),1);self.assertEqual(rows[0]['container'],0)
                self.assertEqual(saved['revision'],before+1)
                for wire in replies:f.feed(wire)
                self.assertEqual(f.c.get(f.corpse_bag),0)
                self.assertEqual(f.c.get(f.bag+4),f.item)
                self.assertEqual([f.c.get(f.ui+x) for x in (0x12e8,0x12f0,0x1800)],[0,0,0])
                self.exchange(sock,request,request)
                self.assertEqual(self.store.get(0)['revision'],saved['revision'])
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            with self.connection() as sock:
                self.enter(sock);self.exchange(sock,request)
                self.assertEqual([i for i in self.store.get(0)['items'] if i['wire_id']==oid],rows)

    def test_native_cancel_releases_corpse_drag_and_allows_fireball(self):
        from test_corpse_loot import CorpsePanelFixture
        from test_fireball import action
        from native_codec import NativeCodec
        corpse=self.seed_corpse_for_panel();oid=corpse['loot_wire_id']
        with self.server(level=10),self.connection() as sock:
            self.enter(sock);self.exchange(sock,struct.pack('<II',0x32c,corpse['wire_id']))
            f=CorpsePanelFixture(self.character['object_id'],corpse['wire_id'],oid)
            for wire in self.exchange(sock,f.pick()):f.feed(wire)
            with self.store.connect() as db:
                target=db.execute("SELECT wire_id FROM encounters WHERE state='alive' ORDER BY wire_id LIMIT 1").fetchone()[0]
            message='대화창과 아이템 조작'.encode('cp949')
            self.assertIn(message,b''.join(self.exchange(sock,action(target))))
            before=self.store.get(0)
            # A foreign/stale cancellation must not release the current item.
            self.exchange(sock,struct.pack('<IBI',0x229,0,oid+500))
            self.assertIn(message,b''.join(self.exchange(sock,action(target))))
            f.cancel();cancel=NativeCodec().player({8:oid},address=0x455990)
            for wire in self.exchange(sock,cancel,cancel,fragmented=True):f.feed(wire)
            after=self.store.get(0)
            self.assertEqual(after['items'],before['items'])
            self.assertEqual(after['revision'],before['revision'])
            self.assertNotIn(message,b''.join(self.exchange(sock,action(target))))
            self.assertEqual(f.c.get(f.corpse_bag),f.item)

    def test_corpse_transfer_wrong_identity_reverse_and_failed_save_keep_item(self):
        from test_corpse_loot import CorpsePanelFixture
        corpse=self.seed_corpse_for_panel();oid=corpse['loot_wire_id']
        with self.server(level=10),self.connection() as sock:
            self.enter(sock)
            for case in ('player','corpse','other','direction','sql'):
                with self.subTest(case=case):
                    self.exchange(sock,struct.pack('<II',0x32c,corpse['wire_id']))
                    f=CorpsePanelFixture(self.character['object_id'],corpse['wire_id'],oid)
                    for wire in self.exchange(sock,f.pick()):f.feed(wire)
                    request=bytearray(f.drop());before=self.store.get(0)
                    if case in ('player','corpse','other'):
                        offset={'player':12,'corpse':16,'other':8}[case]
                        struct.pack_into('<I',request,offset,99)
                    elif case=='direction':request[20]=1
                    else:
                        with self.store.connect() as db:
                            db.execute("CREATE TRIGGER refuse_corpse BEFORE INSERT ON items WHEN NEW.definition_id=135 BEGIN SELECT RAISE(ABORT,'injected'); END")
                    replies=self.exchange(sock,bytes(request))
                    if case=='sql':
                        with self.store.connect() as db:db.execute('DROP TRIGGER refuse_corpse')
                    self.assertEqual(self.store.get(0)['items'],before['items'])
                    self.assertEqual(self.store.get(0)['revision'],before['revision'])
                    for wire in replies:f.feed(wire)
                    self.assertEqual(f.c.get(f.corpse_bag),f.item)
                    self.assertEqual([f.c.get(f.ui+x) for x in (0x12e8,0x12f0,0x1800)],[0,0,0])
            # A valid retry after all refusals must still claim exactly once.
            self.exchange(sock,struct.pack('<II',0x32c,corpse['wire_id']))
            f=CorpsePanelFixture(self.character['object_id'],corpse['wire_id'],oid)
            for wire in self.exchange(sock,f.pick()):f.feed(wire)
            self.exchange(sock,f.drop())
            self.assertEqual(sum(i['wire_id']==oid for i in self.store.get(0)['items']),1)

    def test_wolf_fragmented_input_duplicate_reconnect_and_server_restart(self):
        from arcane.skill_rules import EXPERIENCE
        from test_cat_soul import cat_action
        with self.store.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=14',(EXPERIENCE[21],))
            db.execute('UPDATE characters SET mp=51')
        def saved():
            with self.store.connect() as db:
                return (db.execute('SELECT mp FROM characters').fetchone()[0],
                        db.execute('SELECT experience FROM knowledge_progress WHERE knowledge_id=14').fetchone()[0],
                        [tuple(r) for r in db.execute('SELECT ability_id,generation,state FROM ability_effects ORDER BY ability_id')])
        with self.server(level=9):
            self.assertEqual(self.ready['startup']['migration']['to_version'],12)
            with self.connection() as sock:
                self.enter(sock)
                request=cat_action(args=((7,1272),))
                replies=self.exchange(sock,request,fragmented=True)
                marker=struct.pack('<IBII',1000001,0x1c,1272,1000001)
                self.assertTrue(any(marker in w for w in replies))
                committed=saved()
                self.assertEqual(committed,(16,EXPERIENCE[21]+10,[(1272,1,'ACTIVE')]))
                self.exchange(sock,request)
                self.assertEqual(saved(),committed)
                # Observe this owned connection's EOF before claiming the same
                # slot again; a local close alone does not prove server cleanup.
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(4096):pass
            # Login after an active Wolf uses the Rust serialization path; the
            # old Python v21 serializer is intentionally not an oracle for1272.
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);self.assertEqual(receive(sock)[:1],b'#')
                replies=self.enter(sock)
                self.assertTrue(any(struct.pack('<III',1,1272,0) in w for w in replies),
                    {'saved':saved(),'frame_prefixes':[w[:64].hex() for w in replies]})
                self.assertEqual(saved(),committed)
        with self.server(level=9):
            self.assertEqual(self.ready['startup']['migration']['from_version'],12)
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);receive(sock)
                self.enter(sock);self.assertEqual(saved(),committed)

    @classmethod
    def setUpClass(cls):
        cls.binary = Path(os.environ.get('ARCANE_RUST_SERVER_TEST_BINARY',
            ROOT/'arcane/rust/target/debug'/('arcane-server.exe' if os.name == 'nt' else 'arcane-server')))
        if not cls.binary.is_file(): raise unittest.SkipTest('Rust server must be built')
        if not (SOURCE/'Main.exe').is_file() or not (FIELD_DIR/'K07.fld').is_file():
            raise unittest.SkipTest('preserved executable and fields required')
        cls.assets = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.assets.cleanup)
        original = (SOURCE/'Main.exe').read_bytes()
        cls.runtime = []
        for level in range(19):
            raw, _ = build_client(original, native_dialogue=level >= 1,
                arrival=level >= 2, shop=level >= 3, sell=level >= 4, potions=level >= 5,
                positions=level >= 6, projectiles=level >= 7, arrows=level >= 8, loot_shop=level >= 9, regional=level >= 10, vitals=level >= 11, equipment_sale=level >= 12, frontier=level >= 13, infected=level >= 14, casters=level >= 15, pashat=level >= 16, ice=level >= 17, bank=level >= 18)
            path = Path(cls.assets.name)/f'client-{level}.exe'
            path.write_bytes(raw)
            cls.runtime.append(path)
        cls.catalog = FieldCatalog()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'save.sqlite3'
        self.store = TCPComparisonStore(self.path)
        self.character = self.store.create(0, '연결검사', APPEARANCE)

    @contextmanager
    def server(self, level=4):
        p = subprocess.Popen([str(self.binary), 'serve', '--save', str(self.path), '--port', '0',
            '--runtime', str(self.runtime[level]), '--fields', str(FIELD_DIR)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(p.stdout.readline()), daemon=True).start()
        try:
            line = ready.get(timeout=10)
            self.assertTrue(line, 'server exited before ready')
            self.ready = json.loads(line)
            self.assertTrue(self.ready['world_ready'])
            self.address = ('127.0.0.1', self.ready['listening'])
            yield p
        finally:
            try: _, self.stderr = p.communicate('shutdown\n', timeout=8)
            except subprocess.TimeoutExpired:
                p.kill(); p.communicate(); self.fail('server failed to join and release save lease')
            self.assertEqual(p.returncode, 0, self.stderr)

    @contextmanager
    def connection(self):
        with socket.create_connection(self.address, timeout=3) as sock:
            handshake = receive(sock)
            self.assertEqual(handshake[:1], b'%')
            sock.sendall(LOGIN)
            self.assertEqual(receive(sock),expected_selection(self.store))
            yield sock

    def exchange(self, sock, *payloads, fragmented=False):
        raw = b''.join(frame(b'#', p) for p in payloads) + PING
        if fragmented:
            for byte in raw: sock.sendall(bytes([byte]))
        else: sock.sendall(raw)
        out = []
        while True:
            data = receive(sock)
            if data == PONG: return out
            out.append(data)

    def enter(self, sock):
        out = self.exchange(sock, SELECT, READY)
        self.assertGreaterEqual(len(out), 2)
        return out

    def native_saved_player(self, harness, entry, character=None):
        """Read the actual TCP entry's first actor through the original reader."""
        from test_dungeon_campaign import CampaignNativeTests
        saved=self.store.get(0) if character is None else character
        # The separate serializer supplies only the record extent, not values.
        length=len(CampaignNativeTests().rust(op='player',character=saved,preview=False))
        packet=next(w for w in entry if w[5:9]==struct.pack('<I',0x1204))
        self.assertEqual(packet[15:22],struct.pack('<IBBB',saved['object_id'],2,6,0))
        harness.read_saved_player(packet[22:22+length])
        self.assertEqual(harness.player,saved['object_id'])

    def snapshot(self):
        with self.store.connect() as db:
            result = {}
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
                cursor = db.execute('SELECT * FROM '+row[0]+' ORDER BY rowid')
                keep = [i for i, col in enumerate(cursor.description) if col[0] not in ('created_at', 'updated_at')]
                result[row[0]] = [tuple(row[i] for i in keep) for row in cursor]
            return result

    def test_all_runtime_variants_and_tamper_rejection(self):
        for level, path in enumerate(self.runtime):
            with self.subTest(level=level):
                result = subprocess.run([str(self.binary), 'check-runtime', '--runtime', str(path)], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = dict(dialogue=level>=1, arrival=level>=2, shop=level>=3, sell=level>=4)
                if level>=5: expected['potions'] = True
                if level>=6: expected['positions'] = True
                if level>=7: expected['projectiles'] = True
                if level>=8: expected['arrows'] = True
                if level>=9: expected['loot_shop'] = True
                if level>=10: expected['regional'] = True
                if level>=11: expected.update(vitals=True,archery=True,stack_transfers=True,power_armor=True,detect_enemy=True)
                if level>=12: expected.update(equipment_sale=True,sight=True,mobility=True)
                if level>=13: expected.update(frontier=True)
                if level>=14: expected.update(infected=True)
                if level>=15: expected.update(casters=True)
                if level>=16: expected.update(pashat=True)
                if level>=17: expected.update(ice=True)
                if level>=18: expected.update(bank=True)
                self.assertEqual(json.loads(result.stdout)['client_features'], expected)
                if level >= 4:
                    # Do not retain the formerly accepted but Windows-invalid
                    # identities after repairing the sale section's extent.
                    from arcane import client_sell_patch as sale
                    old = bytearray(path.read_bytes())
                    struct.pack_into('<I', old, sale.SECTION_HEADER+8, len(sale.sell_code()[0]))
                    rejected = Path(self.temp.name)/'old-invalid.exe'
                    rejected.write_bytes(old)
                    check = subprocess.run([str(self.binary), 'check-runtime', '--runtime', str(rejected)],
                                           capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(check.returncode, 0)
                    self.assertIn('unsupported client runtime', check.stderr)
        raw = self.runtime[4].read_bytes()
        for changed in (bytes([raw[0]^1])+raw[1:], raw[:-1], raw+b'\0', raw[:-1]+b'\1', (SOURCE/'Main.exe').read_bytes()):
            path = Path(self.temp.name)/'altered.exe'; path.write_bytes(changed)
            result = subprocess.run([str(self.binary), 'check-runtime', '--runtime', str(path)], capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('unsupported client runtime', result.stderr)

    def test_startup_guard_fails_before_creating_or_modifying_save(self):
        bad = Path(self.temp.name)/'bad.exe'; bad.write_bytes(b'MZ')
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        for path in (self.path, Path(self.temp.name)/'new.sqlite3'):
            for options in (['--runtime', str(bad), '--fields', str(FIELD_DIR)],
                    ['--runtime', str(self.runtime[4])],
                    ['--runtime', str(self.runtime[4]), '--fields', str(Path(self.temp.name)/'absent')]):
                result = subprocess.run([str(self.binary), 'serve', '--save', str(path), '--port', '0', *options], input='', capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('listening', result.stdout)
        self.assertFalse((Path(self.temp.name)/'new.sqlite3').exists())
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)

    def test_ai_geometry_is_required_before_startup_touches_saves(self):
        import shutil
        fields=Path(self.temp.name)/'isolated/field'
        shutil.copytree(FIELD_DIR,fields)
        # All field files exist, but navigation's original resource/sprite/tile
        # evidence is deliberately absent from this disposable runtime root.
        before=hashlib.sha256(self.path.read_bytes()).hexdigest()
        fresh=Path(self.temp.name)/'not-created.sqlite3'
        for path in (self.path,fresh):
            result=subprocess.run([str(self.binary),'serve','--save',str(path),'--port','0',
                '--runtime',str(self.runtime[6]),'--fields',str(fields)],
                input='',capture_output=True,text=True,timeout=10)
            self.assertNotEqual(result.returncode,0)
            self.assertNotIn('listening',result.stdout)
        self.assertFalse(fresh.exists())
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),before)

    def test_fragmented_creation_enter_and_v21_wire_equivalence(self):
        oracle_path = Path(self.temp.name)/'oracle.sqlite3'
        with closing(sqlite3.connect(self.path)) as src, closing(sqlite3.connect(oracle_path)) as dst: src.backup(dst)
        oracle = CharacterStore(oracle_path)
        out = []
        world = LocalWorld(oracle.claim_grant(self.character['id']), oracle, out.append, lambda _: None, catalog=self.catalog)
        with self.server(level=0), self.connection() as sock:
            created = self.exchange(sock, creation(name='연결검사'), fragmented=True)
            self.assertEqual(created, [character_list(self.store.list())])
            world.enter(); world.packet(0x370, READY)
            self.assertEqual(self.enter(sock), split_frames(out))
            c = self.store.get(0)
            potion = next(i for i in c['items'] if i['definition_id'] == 191)
            sequence = [struct.pack('<Iiii', 0x239, 4210, 3699, 0), move_action(path=[(4216, 3700)]),
                pickup(potion, c['object_id']), place(potion, 2, 0, 0), chat('help'), chat('speed 2'),
                chat('tp 4300 3800'), READY, chat('tp back'), READY]
            for payload in sequence:
                out.clear(); world.packet(struct.unpack_from('<I', payload)[0], payload)
                self.assertEqual(self.exchange(sock, payload), split_frames(out), payload.hex())
            expected = oracle.get(0)
            actual = self.store.get(0)
            for key in ('map','x','y','z','hp','mp','revision','items','gold'):
                self.assertEqual(actual[key], expected[key], key)
        # EOF does not replay a save: all actions have already committed.
        self.assertEqual(self.store.get(0)['revision'], expected['revision'])

    def test_duplicate_active_slot_other_slot_and_release_on_eof(self):
        self.store.create(1, '두번째', APPEARANCE)
        with self.server(), self.connection() as first, self.connection() as second:
            self.enter(first)
            self.assertEqual(self.exchange(second, SELECT), [status('이미 접속 중인 캐릭터입니다.')])
            self.assertGreaterEqual(len(self.exchange(second, struct.pack('<IB',0x21b,1), READY)), 3)
            first.shutdown(socket.SHUT_WR)
            self.assertEqual(first.recv(1), b'')
            with self.connection() as third: self.enter(third)

    def test_empty_slot_claim_release_and_creation_during_world_is_fatal(self):
        with self.server(), self.connection() as sock:
            empty = struct.pack('<IB', 0x21b, 2)
            self.assertEqual(self.exchange(sock, empty, empty), [status('선택한 슬롯에 캐릭터가 없습니다.')]*2)
            self.exchange(sock, creation(slot=2, name='세번째'))
            self.exchange(sock, empty, READY)
            before = self.snapshot()
            sock.sendall(frame(b'#', creation(slot=3, name='금지')))
            self.assertEqual(sock.recv(1), b'')
            self.assertEqual(self.snapshot(), before)
            with self.connection() as other:
                self.assertGreaterEqual(len(self.exchange(other, empty, READY)), 3)

    def test_pending_travel_disconnect_retains_committed_position(self):
        with self.server(), self.connection() as sock:
            self.enter(sock)
            before = self.store.get(0)
            self.exchange(sock, chat('tp 1000 2000'))
            self.assertEqual(self.store.get(0)['revision'], before['revision'])
            sock.shutdown(socket.SHUT_WR); self.assertEqual(sock.recv(1), b'')
            with self.connection() as again: self.enter(again)
        after = self.store.get(0)
        self.assertEqual(tuple(after[k] for k in ('map','x','y','z','revision')), tuple(before[k] for k in ('map','x','y','z','revision')))

    def test_native_actual_positions_commit_in_order_without_owner_echo(self):
        from test_client_position import PositionCodec, movement_result
        # These are produced by the original x86 movement and serialization,
        # including collision correction/cancel, not handcrafted endpoints.
        for scenario in ('normal', 'collision', 'cancel'):
            with self.subTest(scenario=scenario):
                # Keep this transport test outside active hunting encounters;
                # monster approach/attack TCP is exercised separately.
                result=movement_result(scenario,4,codec_cls=PositionCodec,
                    start=(3888,3696),goal=(3956,3764))
                packets=[bytes.fromhex(raw) for raw in result['outbound_hex']]
                seed=self.store.get(0);seed.update(x=3888,y=3696,z=0);self.store.save(seed)
                with self.server(level=6), self.connection() as sock:
                    self.enter(sock)
                    for payload in packets:
                        before=self.store.get(0)
                        out=self.exchange(sock,payload)
                        after=self.store.get(0)
                        if struct.unpack_from('<I',payload)[0]!=0x239:
                            continue
                        point=struct.unpack_from('<3i',payload,4)
                        self.assertEqual(tuple(after[k] for k in ('x','y','z')),point)
                        changed=point!=tuple(before[k] for k in ('x','y','z'))
                        self.assertEqual(after['revision'],before['revision']+int(changed))
                        # A committed revision updates the existing shop wallet
                        # guard, but never emits an owner movement/position event.
                        from arcane.shop_protocol import control
                        expected=[control(1,after['object_id'],after['revision'],after['gold'])] if changed else []
                        self.assertEqual(out,expected)
                        self.assertEqual(self.exchange(sock,payload),[])
                        self.assertEqual(self.store.get(0)['revision'],after['revision'])
                    final=self.store.get(0)
                    self.assertEqual([final[k] for k in ('x','y','z')],result['final_position'])
                    sock.shutdown(socket.SHUT_WR);self.assertEqual(sock.recv(1),b'')
                    self.assertEqual(self.store.get(0)['revision'],final['revision'])
                    with self.connection() as again:
                        self.enter(again)
                        self.assertEqual([self.store.get(0)[k] for k in ('x','y','z')],result['final_position'])

    def test_position_reports_before_ready_and_during_travel_do_not_commit(self):
        report=struct.pack('<Iiii',0x239,3900,3720,0)
        with self.server(level=6), self.connection() as sock:
            self.exchange(sock,SELECT)
            before=self.store.get(0)
            self.assertEqual(self.exchange(sock,report),[])
            self.assertEqual(self.store.get(0)['revision'],before['revision'])
            self.exchange(sock,READY,report)
            accepted=self.store.get(0)
            self.assertEqual((accepted['x'],accepted['y']),(3900,3720))
            self.exchange(sock,chat('travel L12'))
            self.assertEqual(self.exchange(sock,report,struct.pack('<Iiii',0x239,3910,3730,0)),[])
            self.assertEqual(self.store.get(0)['revision'],accepted['revision'])
            self.exchange(sock,READY)
            entered=self.store.get(0)
            self.assertEqual(entered['map'],'L12')
            position=struct.pack('<Iiii',0x239,entered['x'],entered['y'],entered['z'])
            self.assertEqual(self.exchange(sock,position,position),[])
            self.assertEqual(self.store.get(0)['revision'],entered['revision'])

    def test_positions_client_enables_rat_approach_attack_and_escape_over_tcp(self):
        with self.server(level=6), self.connection() as sock:
            self.enter(sock)
            hp=self.store.get(0)['hp']
            rat=next(e for e in self.store.ensure_encounters(self.character['id'],'K07') if e['definition_id']==209)
            frames=self.exchange(sock,struct.pack('<Iiii',0x239,4304,3744,0))
            self.assertEqual(self.store.get(0)['hp'],hp)
            deadline=time.monotonic()+4
            while self.store.get(0)['hp']==hp and time.monotonic()<deadline:
                frames.append(receive(sock))
            self.assertEqual(self.store.get(0)['hp'],hp-3)
            self.assertTrue(any(struct.pack('<IB',rat['wire_id'],0x14) in f for f in frames))
            self.exchange(sock,struct.pack('<Iiii',0x239,3600,3696,0))
            time.sleep(.6)
            self.exchange(sock,chat('where'))
            self.assertEqual(self.store.get(0)['hp'],hp-3)
            sock.shutdown(socket.SHUT_WR)
            while sock.recv(65536):pass
            with self.connection() as again:
                self.enter(again)
                self.assertEqual(self.store.get(0)['hp'],hp-3)

    def test_failed_position_save_retains_last_committed_point_on_reconnect(self):
        with self.server(level=6), self.connection() as sock:
            self.enter(sock)
            accepted=struct.pack('<Iiii',0x239,3900,3700,0)
            self.exchange(sock,accepted)
            before=self.snapshot()
            with self.store.connect() as db:
                db.execute("CREATE TRIGGER stop_position AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
            sock.sendall(frame(b'#',struct.pack('<Iiii',0x239,3910,3710,0)))
            self.assertEqual(sock.recv(1),b'')
            self.assertEqual(self.snapshot(),before)
            with self.store.connect() as db:db.execute('DROP TRIGGER stop_position')
            with self.connection() as again:
                self.enter(again)
                saved=self.store.get(0)
                self.assertEqual((saved['x'],saved['y']),(3900,3700))
                self.assertEqual(self.exchange(again,accepted),[])
                self.assertEqual(self.store.get(0)['revision'],saved['revision'])

    def test_two_monsters_detour_and_attack_over_tcp_without_moving_home_saves(self):
        from arcane.world_protocol import parse_action
        rows=self.store.ensure_encounters(self.character['id'],'K07')
        first=next(r for r in rows if r['spawn_key']=='K07/fowl/01')['wire_id']
        second=next(r for r in rows if r['spawn_key']=='K07/fowl/02')['wire_id']
        with self.store.connect() as db:
            db.execute('UPDATE encounters SET x=4368,y=3696 WHERE wire_id=?',(second,))
        with self.server(level=7),self.connection() as sock:
            self.enter(sock)
            self.exchange(sock,struct.pack('<Iiii',0x239,4272,3696,0),target_action(1,first,4272,3696))
            time.sleep(.8)
            self.exchange(sock,struct.pack('<Iiii',0x239,4336,3696,0),target_action(1,second,4336,3696))
            injured={r['wire_id']:r['hp'] for r in self.store.load_encounters(self.character['id'],'K07')}
            self.assertLess(injured[second],40,dict(first=first,second=second,hp=injured,owner_hp=self.store.get(0)['hp']))
            pending=self.exchange(sock,struct.pack('<Iiii',0x239,4208,3696,0))
            attacks={};detour=False;deadline=time.monotonic()+12
            while len(attacks)<2 and time.monotonic()<deadline:
                for wire in pending+self.exchange(sock):
                    body=wire[5:]
                    if body[:4]!=struct.pack('<I',0x1203) or body[8:10]!=b'\x01\0':continue
                    event=body[10:]
                    if len(event)<6 or event[4]!=0x14:continue
                    actor=struct.unpack_from('<I',event)[0]
                    if actor not in (first,second):continue
                    action=parse_action(struct.pack('<I',0x231)+event[5:])
                    if action['kind']==1:attacks[actor]=(action['x'],action['y'])
                    if actor==second and any(y!=3696 for x,y in action['path']):detour=True
                pending=[];time.sleep(.1)
            self.assertEqual(set(attacks),{first,second})
            self.assertTrue(detour)
            self.assertGreaterEqual(sum((attacks[first][i]-attacks[second][i])**2 for i in (0,1)),32**2)
        saved=self.store.load_encounters(self.character['id'],'K07')
        self.assertEqual(next((r['x'],r['y']) for r in saved if r['wire_id']==first),(4304,3696))
        self.assertEqual(next((r['x'],r['y']) for r in saved if r['wire_id']==second),(4368,3696))

    def test_valid_prefix_before_bad_frame_is_durable_without_final_flush(self):
        with self.server(), self.connection() as sock:
            self.enter(sock)
            revision = self.store.get(0)['revision']
            sock.sendall(frame(b'#', struct.pack('<Iiii', 0x239, 4220, 3700, 0)) + b'?\x06\0\0\0x')
            # Arrival emits the wallet before the following invalid frame closes.
            while sock.recv(65536): pass
            saved = self.store.get(0)
            self.assertEqual((saved['x'], saved['y'], saved['revision']), (4220,3700,revision+1))
            with self.connection() as again: self.enter(again)
        self.assertEqual(self.store.get(0)['revision'], revision+1)

    def test_sql_failure_disconnect_releases_slot_without_retry_or_flush(self):
        with self.server(), self.connection() as sock:
            self.enter(sock)
            before = self.snapshot()
            with self.store.connect() as db:
                db.execute("CREATE TRIGGER stop_update AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
            sock.sendall(frame(b'#', struct.pack('<Iiii',0x239,4300,3800,0)))
            self.assertEqual(sock.recv(1), b'')
            self.assertEqual(self.snapshot(), before)
            with self.store.connect() as db: db.execute('DROP TRIGGER stop_update')
            with self.connection() as again:
                self.enter(again); self.exchange(again, struct.pack('<Iiii',0x239,4300,3800,0))
                self.assertEqual(self.store.get(0)['x'],4300)
        self.assertIn('SQLite operation failed', self.stderr)

    def test_native_menu_tokens_commit_once_over_socket(self):
        with self.server(), self.connection() as sock:
            self.enter(sock)
            npc = next(n for n in self.store.ensure_npcs(self.character['id'],'K07') if n['npc_key']=='K07/instructor')
            self.exchange(sock, target_action(2,npc['wire_id']))
            body = self.exchange(sock, body_request('임무 수락'))
            token = token_from_body(b''.join(body))
            before = self.store.get(0)['revision']
            self.exchange(sock, intent_request(token), intent_request(token))
            self.assertEqual(self.store.get(0)['revision'], before+1)
            self.assertEqual(self.store.quest_status(self.character['id'])[0]['state'],'active')
            self.exchange(sock, struct.pack('<I',0x383))
            opened = self.exchange(sock, target_action(2,npc['wire_id']))
            self.assertIn('임무 납품'.encode('cp949'), b''.join(opened))

    def test_original_mouse_menu_request_commits_over_rust_socket(self):
        from test_native_dialogue_patch import DialogueInputFixture
        with self.server(level=10), self.connection() as sock:
            self.enter(sock)
            npc=next(n for n in self.store.ensure_npcs(self.character['id'],'K07')
                     if n['npc_key']=='K07/instructor')
            f=DialogueInputFixture(player_id=self.character['object_id'],
                                   npc_id=npc['wire_id'],open_menu=False)
            # Opening the conversation is a protocol boundary here. Selection
            # starts at the patched main window's DOWN/UP, not a handcrafted226.
            for wire in self.exchange(sock,target_action(2,npc['wire_id'])):
                f.dispatch(wire)
            self.assertEqual(f.scope['seen'],['#init'])
            for wire in self.exchange(sock,*f.outbound):f.dispatch(wire)
            self.assertEqual(f.c.get(0x58173c),0)
            f.outbound.clear()
            before=self.store.get(0)['revision']
            f.click()
            self.assertEqual(len(f.outbound),1)
            self.assertEqual(struct.unpack_from('<I',f.outbound[0])[0],0x226)
            response=self.exchange(sock,*f.outbound);f.outbound.clear()
            self.assertIsNone(self.store.quest_status(self.character['id'])[0])
            for wire in response:f.dispatch(wire)
            self.assertEqual([struct.unpack_from('<I',p)[0] for p in f.outbound],[0x242,0x383,0x23a])
            commit=list(f.outbound)
            self.exchange(sock,*commit,fragmented=True)
            self.assertEqual(self.store.quest_status(self.character['id'])[0]['state'],'active')
            self.assertEqual(self.store.get(0)['revision'],before+1)
            self.assertEqual(f.c.get(f.player+0x3fa8),0)
            # A replay must not create another quest or advance the save again.
            self.exchange(sock,*commit)
            self.assertEqual(self.store.get(0)['revision'],before+1)
            reopened=self.exchange(sock,target_action(2,npc['wire_id']))
            self.assertIn('임무 납품'.encode('cp949'),b''.join(reopened))

    def test_journey_native_tour_lost_reward_reply_and_restart(self):
        # Seed only the separately tested training/equipment prerequisites.
        self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            db.execute("INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(1,'local_chickenmeat_v1','completed')")
            for key in ('local_quest_buckler_v1','local_quest_dagger_v1'):
                db.execute("INSERT INTO inventory_grants(owner_id,grant_key,state) VALUES(1,?,'claimed')",(key,))
        def progress():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT gold FROM characters WHERE id=1').fetchone()[0],
                        db.execute("SELECT quest_key,state,reward_gold,completion_receipt FROM quest_progress WHERE owner_id=1 AND quest_key LIKE 'local_marathon_v1%' ORDER BY quest_key").fetchall())
        def intent(sock,key):
            with closing(sqlite3.connect(self.path)) as db:
                npc=db.execute("SELECT wire_id FROM npc_instances WHERE owner_id=1 AND npc_key='K07/instructor'").fetchone()[0]
            opened=self.exchange(sock,target_action(2,npc))
            self.assertIn(key.encode('cp949'),b''.join(opened))
            return intent_request(token_from_body(b''.join(self.exchange(sock,body_request(key)))))
        with self.server(level=8):
            with self.connection() as sock:
                self.enter(sock);request=intent(sock,'임무 수락')
                self.exchange(sock,request,request,struct.pack('<I',0x383),fragmented=True)
                for map_id in ('M07','I09','L12','K07'):
                    before=progress();self.exchange(sock,chat('travel '+map_id),fragmented=True)
                    self.assertEqual(progress(),before)
                    self.exchange(sock,READY,READY,fragmented=True)
                self.exchange(sock,struct.pack('<Iiii',0x239,4208,3696,0))
                request=intent(sock,'임무 납품');gold=progress()[0]
                sock.sendall(frame(b'#',request));sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass  # Deliberately discard the reward response.
            accepted=progress()
            self.assertEqual(accepted[0],gold+400)
            self.assertEqual(len(accepted[1]),5)
            self.assertEqual(accepted[1][0][1:3],('completed',400))
            self.assertRegex(accepted[1][0][3],r'^[0-9a-f]{24}$')
            with self.connection() as sock:
                self.enter(sock)
                self.exchange(sock,request,chat('talk instructor'),chat('journey turnin'))
                self.assertEqual(progress(),accepted)
        with self.server(level=8), self.connection() as sock:
            self.enter(sock);self.exchange(sock,request,chat('talk instructor'),chat('journey turnin'))
            self.assertEqual(progress(),accepted)

    def test_native_purchase_commit_and_reconnect_receipt(self):
        c = self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
            db.execute('UPDATE items SET quantity=2 WHERE owner_id=? AND definition_id=191',(c['id'],))
        place_for_npc(self.store,c['id'],'K07/pharmacist')
        with self.server(), self.connection() as sock:
            self.enter(sock)
            npc = next(n for n in self.store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/pharmacist')['wire_id']
            self.exchange(sock,target_action(2,npc),body_request('포션 구입'))
            offer = self.exchange(sock, struct.pack('<II',0x32c,npc))
            record = next(RECORD.unpack(f[5:]) for f in offer if f[5:9]==b'SHOP')
            stock = record[10]
            self.exchange(sock,buy_wire(stock,2,npc))
            saved = self.store.get(0)
            self.assertEqual(saved['gold'],450)
            self.assertEqual(next(i['quantity'] for i in saved['items'] if i['definition_id']==191),4)
            before = self.snapshot()
            sock.shutdown(socket.SHUT_WR); self.assertEqual(sock.recv(1),b'')
            with self.connection() as again:
                self.enter(again); self.exchange(again,buy_wire(stock,2,npc))
            self.assertEqual(self.snapshot(),before)

    def test_native_sale_sql_failure_then_retry_in_new_session(self):
        from test_client_sell_patch import SellHarness
        c = self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            food = self.store._allocate_wire_id(db)
            db.execute("INSERT INTO items VALUES(?,?,135,1,0,2,0,'tcp-meat')",(food,c['id']))
        place_for_npc(self.store,c['id'],'K07/food')
        with self.server():
            for fail in (True,False):
                with socket.create_connection(self.address,timeout=3) as sock:
                    session=struct.unpack_from('<I',receive(sock),6)[0]
                    sock.sendall(LOGIN);receive(sock);entry=self.enter(sock)
                    npc = next(n for n in self.store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/food')['wire_id']
                    h=SellHarness(self.runtime[4].read_bytes(),session,food_id=food,food_slot=2)
                    h.identity(c['object_id'],npc);self.native_saved_player(h,entry)
                    self.assertEqual(bytes(h.c.uc.mem_read(h.food+0x9e,1)),b'\xff')
                    for wire in entry:
                        if wire[5:9]==b'SHOP':h.feed(wire)
                    self.exchange(sock,target_action(2,npc),body_request('닭고기 판매'))
                    h.open_sale();offer = self.exchange(sock,h.requests[-1])
                    record = next(RECORD.unpack(f[5:]) for f in offer if f[5:9]==b'SHOP')
                    epoch = record[8]
                    for wire in offer:h.feed(wire)
                    h.select();h.confirm();request=h.requests[-1]
                    self.assertEqual(request,sell_wire(food,epoch,npc))
                    if fail:
                        before=self.snapshot()
                        with self.store.connect() as db:
                            db.execute("CREATE TRIGGER stop_trade AFTER INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
                        sock.sendall(frame(b'#',request))
                        self.assertEqual(sock.recv(1),b'')
                        self.assertEqual(self.snapshot(),before)
                        with self.store.connect() as db: db.execute('DROP TRIGGER stop_trade')
                    else:
                        self.exchange(sock,request,request,fragmented=True)
                        self.assertEqual(self.store.get(0)['gold'],8)
                        self.assertFalse(any(i['wire_id']==food for i in self.store.get(0)['items']))

    def test_idle_tick_delivers_delayed_counterattack(self):
        with self.server(), self.connection() as sock:
            self.enter(sock)
            rows = self.store.ensure_encounters(self.character['id'],'K07')
            target = min(rows,key=lambda row:row['spawn_key'])
            self.exchange(sock,struct.pack('<Iiii',0x239,target['x'],target['y'],target['z']))
            immediate = self.exchange(sock,target_action(1,target['wire_id']))
            self.assertTrue(immediate)
            before = self.store.get(0)['revision']
            counter = receive(sock)
            player = self.store.get(0)['object_id']
            actor = dict(npc=True, creature=target['definition_id'], object_id=target['wire_id'], x=target['x'], y=target['y'])
            self.assertEqual(counter,batch(player,[creature_attack(actor,player)]))
            self.assertEqual(self.store.get(0)['revision'],before)

    def test_leglock_fragmented_lost_reply_reconnect_and_server_restart(self):
        self.targeted_status_lost_reply(1041,6,16,10)


    def test_explosion_fragmented_commit_lost_reply_kill_replay_and_restart(self):
        from test_explosion import action
        from arcane.skill_rules import EXPERIENCE
        self.store.claim_grant(self.character['id'])
        targets=self.store.ensure_encounters(self.character['id'],'K07')
        target=next(t for t in targets if t['spawn_key']=='K07/fowl/01')
        with self.store.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[31],))
            db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target['wire_id'],))
            db.execute("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=? WHERE wire_id<>?",(int(time.time()*1000)+60000,target['wire_id']))
        def status():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT mp,experience,kills FROM characters').fetchone(),
                    db.execute('SELECT experience FROM knowledge_progress WHERE knowledge_id=3').fetchone()[0],
                    db.execute('SELECT * FROM kill_claims').fetchall(),
                    db.execute('SELECT * FROM corpses').fetchall())
        with self.server(level=11):
            with self.connection() as sock:
                self.enter(sock);time.sleep(1.05);before=status()
                request=frame(b'#',action(target['wire_id']))
                sock.sendall(request[:-3]);self.assertEqual(status(),before)
                sock.sendall(request[-3:])
                deadline=time.monotonic()+3
                while not status()[2]:
                    self.assertLess(time.monotonic(),deadline);time.sleep(.025)
                committed=status()
                self.assertEqual(committed[0][0],before[0][0]-28)
                self.assertEqual(committed[1],EXPERIENCE[31]+1)
                self.assertEqual((len(committed[2]),len(committed[3])),(1,1))
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            with self.connection() as sock:
                self.enter(sock);self.assertEqual(status(),committed)
                self.exchange(sock,action(target['wire_id']),READY,READY,fragmented=True)
                self.assertEqual(status(),committed)
        with self.server(level=11),self.connection() as sock:
            self.enter(sock);self.assertEqual(status(),committed)
            self.exchange(sock,action(target['wire_id']),fragmented=True)
            self.assertEqual(status(),committed)

    def support_lost_reply_reconnect(self,module,feature,levels):
        from importlib import import_module
        specs=import_module(module);action=specs.action;SPECS=specs.SPECS
        from arcane.skill_rules import EXPERIENCE
        self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            for knowledge,level in levels:
                db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=?',(EXPERIENCE[level],knowledge))
        def status():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT mp FROM characters').fetchone()[0],
                    db.execute("SELECT ability_id,generation,cast_at_epoch_ms,expires_at_epoch_ms FROM ability_effects WHERE state='ACTIVE' ORDER BY ability_id").fetchall(),
                    db.execute('SELECT knowledge_id,experience FROM knowledge_progress WHERE knowledge_id IN (2,14) ORDER BY knowledge_id').fetchall())
        with self.server(level=12):
            self.assertTrue(self.ready['client_features'][feature])
            self.assertEqual(self.ready['startup']['migration']['to_version'],23)
            for ability,knowledge,level,cost,gain,duration,effect in SPECS:
                with self.connection() as sock:
                    self.enter(sock);self.exchange(sock,chat('heal'));time.sleep(1.05);before=status()
                    # No receipt consumption: send fragments, discard all reply bytes.
                    for byte in frame(b'#',action(ability)):sock.sendall(bytes([byte]))
                    deadline=time.monotonic()+3
                    while not any(e[0]==ability for e in status()[1]):
                        self.assertLess(time.monotonic(),deadline);time.sleep(.025)
                    committed=status()
                    self.assertEqual(committed[0],before[0]-cost)
                    self.assertEqual(dict(committed[2])[knowledge],dict(before[2])[knowledge]+gain)
                    row=next(e for e in committed[1] if e[0]==ability)
                    self.assertEqual(row[3]-row[2],duration)
                    sock.shutdown(socket.SHUT_WR)
                    while sock.recv(65536):pass
                with self.connection() as sock:
                    self.enter(sock);self.assertEqual(status(),committed);time.sleep(1.05)
                    replies=self.exchange(sock,action(ability),READY,READY,fragmented=True)
                    attach=struct.pack('<IBII',self.character['object_id'],0x1c,ability,self.character['object_id'])
                    self.assertFalse(any(attach in f for f in replies));self.assertEqual(status(),committed)
        with self.server(level=12),self.connection() as sock:
            self.enter(sock);self.assertEqual(status(),committed)
        # The older runtime leaves these persisted effects intact and rejects new casts.
        with self.server(level=11),self.connection() as sock:
            self.assertNotIn(feature,self.ready['client_features'])
            self.enter(sock);self.exchange(sock,*(action(spec[0]) for spec in SPECS),fragmented=True)
            self.assertEqual(status(),committed)
        # Offline expiry uses a valid historical interval, never an impossible duration.
        with self.store.connect() as db:
            now=int(time.time()*1000)
            for ability,knowledge,level,cost,gain,duration,effect in SPECS:
                db.execute('UPDATE ability_effects SET cast_at_epoch_ms=?,expires_at_epoch_ms=?,last_seen_epoch_ms=? WHERE ability_id=?',
                    (now-duration-2000,now-2000,now-duration-2000,ability))
        with self.server(level=12),self.connection() as sock:
            self.enter(sock);expired=status()
            self.assertEqual(expired[1],[])
            self.assertEqual((expired[0],expired[2]),(committed[0],committed[2]))

    def test_sight_native_selection_lost_reply_duplicate_reconnect_and_restart(self):
        self.support_lost_reply_reconnect("test_daylight","sight",((14,11),))

    def test_mobility_native_selection_lost_reply_duplicate_reconnect_and_restart(self):
        self.support_lost_reply_reconnect("test_mobility","mobility",((2,6),(14,31)))

    def test_power_armor_self_click_lost_reply_duplicate_restart_and_expiry(self):
        from test_power_armor import action
        self.self_buff_lost_reply(1046,41,48,lambda player:action(player))

    def test_detect_enemy_selection_lost_reply_duplicate_restart_and_expiry(self):
        from test_detect_enemy import action
        self.self_buff_lost_reply(1044,21,32,lambda player:action())

    def self_buff_lost_reply(self,ability,level,cost,action):
        from arcane.skill_rules import EXPERIENCE
        self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[level],))
        def status():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT mp FROM characters').fetchone()[0],
                    db.execute("SELECT generation,cast_at_epoch_ms,expires_at_epoch_ms FROM ability_effects WHERE ability_id=? AND state='ACTIVE'",(ability,)).fetchall(),
                    db.execute('SELECT experience FROM knowledge_progress WHERE knowledge_id=3').fetchone()[0])
        player=self.character['object_id']
        with self.server(level=11):
            self.assertTrue(self.ready['client_features']['power_armor'])
            self.assertTrue(self.ready['client_features']['detect_enemy'])
            self.assertEqual(self.ready['startup']['migration']['to_version'],21)
            with self.connection() as sock:
                self.enter(sock);time.sleep(1.05);mp=status()[0]
                self.exchange(sock,action(player),fragmented=True)
                deadline=time.monotonic()+3
                while not status()[1]:
                    self.assertLess(time.monotonic(),deadline);time.sleep(.025)
                committed=status()
                self.assertEqual(committed[0],mp-cost);self.assertEqual(committed[2],EXPERIENCE[level]+1)
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            with self.connection() as sock:
                self.enter(sock);self.assertEqual(status(),committed);time.sleep(1.05)
                replies=self.exchange(sock,action(player),READY,READY,fragmented=True)
                attach=struct.pack('<IBII',player,0x1c,ability,player)
                self.assertFalse(any(attach in f for f in replies));self.assertEqual(status(),committed)
        with self.server(level=11),self.connection() as sock:
            self.enter(sock);self.assertEqual(status(),committed)
            deadline=time.monotonic()+32
            while status()[1]:
                self.assertLess(time.monotonic(),deadline,'Self buff survived its deadline')
                self.exchange(sock,READY);time.sleep(.1)
            self.assertEqual((status()[0],status()[2]),(mp-cost,EXPERIENCE[level]+1))

    def test_enervation_fragmented_lost_reply_reconnect_and_server_restart(self):
        self.targeted_status_lost_reply(1043,16,28,14)

    def targeted_status_lost_reply(self,ability,level,cost,limit):
        from test_enervation import action as targeted_action
        def action(target):return targeted_action(target,ability=ability)
        from arcane.skill_rules import EXPERIENCE
        self.store.claim_grant(self.character['id'])
        targets=self.store.ensure_encounters(self.character['id'],'K07')
        target=next(t for t in targets if t['spawn_key']=='K07/fowl/01')
        with self.store.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[level],))
            db.execute("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=? WHERE wire_id<>?",(int(time.time()*1000)+60000,target['wire_id']))
        def status():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT mp FROM characters').fetchone()[0],db.execute('SELECT * FROM target_effects').fetchall(),db.execute('SELECT experience FROM knowledge_progress WHERE knowledge_id=3').fetchone()[0])
        with self.server(level=10):
            self.assertEqual(self.ready['startup']['migration']['to_version'],19)
            with self.connection() as sock:
                self.enter(sock);time.sleep(1.05);mp=status()[0]
                self.exchange(sock,action(target['wire_id']),fragmented=True)
                deadline=time.monotonic()+3
                while not status()[1]:
                    self.assertLess(time.monotonic(),deadline,'target status did not commit')
                    time.sleep(.025)
                committed=status();self.assertEqual(committed[0],mp-cost);self.assertEqual(committed[2],EXPERIENCE[level]+1)
                # Discard the entire committed response, then reconnect.
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            with self.connection() as sock:
                self.enter(sock);self.assertEqual(status()[0],mp-cost)
                self.assertEqual(status()[1][0][:-1],committed[1][0][:-1])
                time.sleep(1.05)
                replies=self.exchange(sock,action(target['wire_id']),READY,READY,fragmented=True)
                attach=struct.pack('<IBII',target['wire_id'],0x1c,ability,self.character['object_id'])
                self.assertFalse(any(attach in f for f in replies));self.assertEqual(status()[0],mp-cost)
        with self.server(level=10),self.connection() as sock:
            self.enter(sock);self.assertEqual(status()[0],mp-cost)
            self.assertEqual(status()[2],EXPERIENCE[level]+1)
            deadline=time.monotonic()+limit
            while status()[1]:
                self.assertLess(time.monotonic(),deadline,'status survived original deadline')
                self.exchange(sock,READY);time.sleep(.05)
            self.assertEqual(status()[0],mp-cost)

    def test_native_fireball_launch_and_impact_over_idle_tcp(self):
        from test_fireball import action
        with self.server(), self.connection() as sock:
            self.enter(sock)
            target=min(self.store.ensure_encounters(self.character['id'],'K07'),key=lambda row:row['spawn_key'])
            time.sleep(1.05)
            self.exchange(sock,bytes.fromhex('4b02000000000800'))
            prior=self.store.get(0);started=time.monotonic()
            self.assertEqual(self.exchange(sock,action(target['wire_id'],prior['x'],prior['y'])),[])
            marker=struct.pack('<IBI',prior['object_id'],24,148)
            def until(signature):
                for _ in range(16):
                    packet=receive(sock)
                    if signature in packet:return packet
                self.fail('native spell event missing among bounded replies')
            until(marker)
            self.assertGreaterEqual(time.monotonic()-started,.60)
            self.assertEqual(self.store.get(0)['mp'],prior['mp']-10)
            until(struct.pack('<IB',target['wire_id'],11))
            self.assertGreaterEqual(time.monotonic()-started,1.20)
            saved=self.store.get(0)
            self.assertEqual(saved['knowledge_xp'][3],prior['knowledge_xp'][3]+1)
            current=next(t for t in self.store.load_encounters(saved['id'],'K07') if t['wire_id']==target['wire_id'])
            self.assertIn(target['hp']-current['hp'],range(10,19))

    def test_projectile_client_arms_then_cancels_before_map_load_and_reconnects(self):
        from test_fireball import action
        from test_projectile_control import controls
        with self.server(level=7), self.connection() as sock:
            self.enter(sock)
            target=min(self.store.ensure_encounters(self.character['id'],'K07'),key=lambda row:row['spawn_key'])
            time.sleep(1.05)
            prior=self.store.get(0)
            self.exchange(sock,action(target['wire_id'],prior['x'],prior['y']))
            launch=[]
            signature=struct.pack('<IBI',prior['object_id'],24,148)
            for _ in range(16):
                packet=receive(sock);launch.append(packet.hex())
                if signature in packet:break
            else:self.fail('projectile launch missing')
            arm=controls(launch)
            self.assertEqual([(r[2],r[6],r[7]) for r in arm],[(1,1,target['wire_id'])])
            self.assertEqual(self.store.get(0)['mp'],prior['mp']-10)
            changed=self.exchange(sock,chat('travel L12'))
            cancel=controls([p.hex() for p in changed])
            self.assertEqual([(r[2],r[6],r[7]) for r in cancel],[(2,1,target['wire_id'])])
            self.assertEqual(changed[0][5:9],b'PFX1')
        self.assertEqual(self.store.get(0)['map'],'K07')
        with self.server(level=7), self.connection() as sock:
            frames=self.enter(sock)
            self.assertFalse(controls([p.hex() for p in frames]))
            self.assertEqual(self.store.get(0)['mp'],prior['mp']-10)

    def test_archer_runtime_migrates_and_commits_delayed_hit_then_cancels_on_travel(self):
        from test_arrows import controls
        c = self.store.claim_grant(self.character['id'])
        self.store.ensure_encounters(c['id'],'K07')
        with self.store.connect() as db:
            db.execute("UPDATE encounters SET definition_id=162,x=4400,y=3696 WHERE spawn_key='K07/fowl/01'")
        with self.server(level=8), self.connection() as sock:
            self.assertEqual(self.ready['startup']['migration']['to_version'],12)
            self.assertTrue(Path(self.ready['startup']['migration']['backup']).is_file())
            pending = [p.hex() for p in self.enter(sock)]
            def until(op, token):
                deadline = time.monotonic()+4
                while not any(r[2]==op and r[6]==token for r in controls(pending)):
                    self.assertLess(time.monotonic(),deadline,'arrow response missing')
                    pending.append(receive(sock).hex())
            until(1,1)
            self.assertEqual(self.store.get(0)['hp'],c['hp'])
            until(3,1)
            self.assertEqual(self.store.get(0)['hp'],c['hp']-6)
            until(1,2)
            changed = self.exchange(sock,chat('travel L12'))
            self.assertEqual([(r[2],r[6]) for r in controls([p.hex() for p in changed])],[(2,2)])
            # The ARM may already have been read while its following native
            # effect is buffered. Assert ordering against map load, not all
            # frames that happened to arrive after the travel request.
            cancel = next(i for i,p in enumerate(changed) if p[5:9] == b'PFX2')
            load = next(i for i,p in enumerate(changed) if p[5:9] == struct.pack('<I',0x21f))
            self.assertLess(cancel,load)
        with self.server(level=8), self.connection() as sock:
            # Select without READY: no unresolved shot can be replayed.
            selected = self.exchange(sock, SELECT)
            self.assertFalse(controls([p.hex() for p in selected]))
            self.assertEqual(self.store.get(0)['hp'],c['hp']-6)

    def test_fragmented_dungeon_travel_keeps_timers_and_disconnect_discards_arrows(self):
        from test_arrows import controls
        c=self.store.claim_grant(self.character['id'])
        for command in ('migrate-campaign-store','check-store'):
            result=subprocess.run([str(self.binary),command,'--save',str(self.path)],
                input=json.dumps(dict(op='ensure_encounters',owner=c['id'],map='OLD'))+'\n' if command=='check-store' else '',
                text=True,encoding='utf-8',capture_output=True,timeout=15,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(result.returncode,0,result.stderr)
        with self.store.connect() as db:
            x,y=db.execute("SELECT x,y FROM encounters WHERE spawn_key='OLD/archer/01'").fetchone()
            db.execute("UPDATE characters SET map='OLD',x=?,y=?",(x+80,y))
        with self.server(level=8):
            with self.connection() as sock:
                pending=[p.hex() for p in self.enter(sock)]
                request=frame(b'#',chat('home'))
                sock.sendall(request[:-3])
                # An incomplete input frame must not stall idle combat timers
                # or commit part of a travel command.
                deadline=time.monotonic()+5
                while not any(r[2]==1 and r[6]==2 for r in controls(pending)):
                    self.assertLess(time.monotonic(),deadline,'second arrow missing during partial input')
                    pending.append(receive(sock).hex())
                self.assertIn((3,1),[(r[2],r[6]) for r in controls(pending)])
                saved=self.store.get(0)
                self.assertEqual((saved['map'],saved['x'],saved['y'],saved['hp']),('OLD',x+80,y,c['hp']-6))
                sock.sendall(request[-3:]+PING)
                changed=[]
                while True:
                    packet=receive(sock)
                    if packet==PONG:break
                    changed.append(packet)
                self.assertIn((2,2),[(r[2],r[6]) for r in controls([p.hex() for p in changed])])
                cancel=next(i for i,p in enumerate(changed) if p[5:9]==b'PFX2')
                load=next(i for i,p in enumerate(changed) if p[5:9]==struct.pack('<I',0x21f))
                self.assertLess(cancel,load)
                # EOF halfway through READY must release the slot, retain the
                # committed OLD position, and drop the cancelled shot forever.
                sock.sendall(frame(b'#',READY)[:3]);sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            with self.connection() as sock:
                frames=self.exchange(sock,SELECT)
                self.assertFalse(controls([p.hex() for p in frames]))
                saved=self.store.get(0)
                self.assertEqual((saved['map'],saved['x'],saved['y'],saved['hp']),('OLD',x+80,y,c['hp']-6))

    def test_dungeon_boss_loot_lost_reply_and_reconnect_over_tcp(self):
        def assert_settled_corpse(entry, corpse_id):
            # Keep this test runnable alone; another test's imports must not
            # supply the preserved combat fixture's search path implicitly.
            combat_path = str(ROOT / 'inspection/combat-research')
            if combat_path not in sys.path:
                sys.path.insert(0, combat_path)
            from native_codec import ARC, BUF
            from probe_native_combat import prepared, death_wire
            c,player,animal,_,target=prepared(181)
            c.real_creature_refresh.add(181)
            c.dispatch(player['object_id'],[death_wire(animal,player['object_id'])])
            c.reading=False
            for _ in range(128):c.call(0x484b00,target,[0])
            terminal=c.get(target+0x28)
            marker=struct.pack('<IBH',corpse_id,2,6)
            matches=[packet[packet.index(marker)+len(marker):]
                     for packet in entry if marker in packet]
            self.assertEqual(len(matches),1,'expected one full corpse in actual TCP entry')
            raw=matches[0];clone=c.construct();c.reading=True
            c.put(0x583008,3);c.uc.mem_write(BUF,raw)
            c.put(ARC+0x14,1);c.put(ARC+0x24,BUF);c.put(ARC+0x28,BUF+len(raw))
            c.call(0x472710,clone,[ARC])
            self.assertEqual(c.uc.mem_read(c.get(ARC+0x24),1),b'\0')
            c.reading=False;c.call(0x468f70,clone)
            self.assertEqual(c.get(clone+0x48),corpse_id)
            self.assertEqual(c.uc.mem_read(clone+0x66,2),b'\0\0')
            self.assertEqual(c.get(clone+0x28),terminal)

        self.store.claim_grant(self.character['id'])
        for command in ('migrate-campaign-store','check-store'):
            result=subprocess.run([str(self.binary),command,'--save',str(self.path)],
                input=json.dumps(dict(op='ensure_encounters',owner=1,map='OLD'))+'\n' if command=='check-store' else '',
                text=True,encoding='utf-8',capture_output=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
        with self.store.connect() as db:
            target=db.execute("SELECT wire_id,x,y FROM encounters WHERE spawn_key='OLD/acheron/01'").fetchone()
            db.execute("UPDATE characters SET map='OLD',x=?,y=?",target[1:])
            db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target[0],))
        def progress():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT experience,kills FROM characters').fetchone(),
                        db.execute("SELECT state,respawn_due_epoch_ms FROM encounters WHERE spawn_key='OLD/acheron/01'").fetchone(),
                        db.execute('SELECT wire_id,definition_id,container,slot FROM items WHERE definition_id=2054').fetchall(),
                        db.execute("SELECT count(*) FROM kill_claims WHERE spawn_key='OLD/acheron/01'").fetchone()[0])
        with self.server(level=8):
            with self.connection() as sock:
                self.enter(sock)
                self.exchange(sock,target_action(1,target[0],*target[1:]))
                with closing(sqlite3.connect(self.path)) as db:
                    corpse,wire=db.execute('SELECT wire_id,loot_wire_id FROM corpses WHERE definition_id=181').fetchone()
                item=dict(wire_id=wire,definition_id=2054,quantity=1)
                self.exchange(sock,struct.pack('<II',0x32c,corpse),pickup(item,corpse))
                request=place(item,2,20,1)
                sock.sendall(frame(b'#',request));sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass  # Discard the transfer response.
            before=progress()
            self.assertEqual(before,((320,1),('defeated',None),[(wire,2054,2,20)],1))
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);receive(sock)
                assert_settled_corpse(self.enter(sock),corpse)
                self.exchange(sock,request,target_action(1,target[0],*target[1:]))
                self.assertEqual(progress(),before)
        with self.server(level=8):
            self.assertIsNone(self.ready['startup']['migration']['backup'])
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);receive(sock)
                assert_settled_corpse(self.enter(sock),corpse)
                self.exchange(sock,chat('home'),READY,chat('travel OLD'),READY)
                self.assertEqual(progress(),before)
    def test_idle_healing_persists_after_ready(self):
        with self.store.connect() as db: db.execute('UPDATE characters SET hp=1 WHERE slot=0')
        with self.server(), self.connection() as sock:
            self.exchange(sock,SELECT)
            before = self.store.get(0)['revision']
            self.exchange(sock,READY)
            sock.settimeout(12)
            wallet = receive(sock)
            health = receive(sock)
            self.assertEqual(wallet[5:9],b'SHOP')
            self.assertEqual(struct.unpack_from('<I',health,5)[0],0x1203)
            saved = self.store.get(0)
            self.assertEqual((saved['hp'],saved['revision']),(6,before+1))

    def test_full_hp_and_mp_bag_and_quick_use_preserve_connection_and_save(self):
        from test_magic_potion import use_item
        c = self.store.claim_grant(self.character['id'])
        hp_id = next(i['wire_id'] for i in c['items'] if i['definition_id'] == 191)
        mp_id = 110000000
        with self.store.connect() as db:
            # This fixture is race0: original 4829d0 uses STA * 6.
            self.assertEqual(c['appearance'][10], 0)
            db.execute('UPDATE characters SET hp=?,mp=?', (c['appearance'][3]*6, c['max_mp']))
            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,193,2,0,2,0)',
                       (mp_id, c['id']))
        for container in (0, 2):
            with self.subTest(container=container):
                with self.store.connect() as db:
                    db.execute('UPDATE items SET container=? WHERE wire_id IN (?,?)', (container, hp_id, mp_id))
                with self.server(level=11):
                    with socket.create_connection(self.address, timeout=3) as sock:
                        receive(sock); sock.sendall(LOGIN); receive(sock); self.enter(sock)
                        before = self.snapshot()
                        for item_id, notice in ((hp_id, 'HP가 가득'), (mp_id, 'MP가 가득')):
                            replies = self.exchange(sock, use_item(item_id, c['x'], c['y']), fragmented=True)
                            self.assertIn(notice.encode('cp949'), b''.join(replies))
                            self.assertEqual(self.snapshot(), before)
                        self.assertEqual(self.exchange(sock), [])  # second PONG on the same session

    def test_magic_potion_lost_response_reconnect_and_full_mp_keep_connection(self):
        from test_magic_potion import use_item
        c = self.store.claim_grant(self.character['id'])
        potion_id = 110000000
        with self.store.connect() as db:
            db.execute('UPDATE characters SET mp=0')
            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,193,2,2,20,0)',
                       (potion_id,c['id']))
        def saved():
            # Python remains the legacy reference and deliberately cannot
            # decode the new 193 inventory; inspect only this temporary DB.
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT hp,mp,revision FROM characters').fetchone(),
                        db.execute('SELECT quantity,container,slot FROM items WHERE wire_id=?',(potion_id,)).fetchone())
        with self.server():
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);receive(sock);self.enter(sock)
                before=saved()
                sock.sendall(frame(b'#',use_item(potion_id,c['x'],c['y'])))
                # Process the input and close without interpreting its response.
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536): pass
            after=saved()
            self.assertEqual(after,((before[0][0],c['max_mp'],before[0][2]+1),(1,2,20)))
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);receive(sock);self.enter(sock)
                current=saved()
                replies=self.exchange(sock,use_item(potion_id,c['x'],c['y']),fragmented=True)
                self.assertTrue(replies)  # normal full-MP notice, then PONG
                self.assertEqual(saved(),current)

    def test_dual_shop_x86_purchase_use_fireball_and_lost_purchase_reply(self):
        from test_client_potion_patch import PotionHarness
        from test_magic_potion import use_item
        from test_fireball import action
        c = self.store.claim_grant(self.character['id'])
        self.store.ensure_encounters(c['id'], 'K07')
        c = place_for_npc(self.store, c['id'], 'K07/pharmacist')
        npc = next(n for n in self.store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/pharmacist')
        target = self.store.load_encounters(c['id'], 'K07')[0]
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=500,mp=0')
            db.execute('UPDATE items SET quantity=2 WHERE definition_id=191')
            db.execute('UPDATE encounters SET x=?,y=? WHERE wire_id=?', (c['x']+80,c['y'],target['wire_id']))
        def values():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT gold,mp,revision FROM characters').fetchone(),
                        db.execute('SELECT wire_id,quantity FROM items WHERE definition_id=193').fetchone(),
                        db.execute('SELECT count(*) FROM trade_receipts').fetchone()[0])
        with self.server(level=5):
            with socket.create_connection(self.address,timeout=3) as sock:
                session = struct.unpack_from('<I',receive(sock),6)[0]
                sock.sendall(LOGIN); receive(sock)
                entry = self.enter(sock)
                h = PotionHarness(self.runtime[5].read_bytes(), session)
                h.identity(c['object_id'], npc['wire_id'])
                for wire in entry:
                    if wire[5:9]==b'SHOP': h.feed(wire)
                self.exchange(sock, target_action(2,npc['wire_id']))
                self.exchange(sock, body_request('포션 구입'))
                h.open()
                for wire in self.exchange(sock,h.requests[-1]): h.feed(wire)
                h.select_potion(1,2); h.confirm_potion()
                request = h.requests[-1]
                replies = self.exchange(sock,request,request,fragmented=True)
                for wire in replies[:2]: h.feed(wire)
                self.assertEqual(h.phase(),0)
                self.assertEqual((values()[0][0], values()[1][1], values()[2]), (430,2,1))
                self.exchange(sock,struct.pack('<I',0x383))
                self.exchange(sock,use_item(values()[1][0],c['x'],c['y']))
                restored = values()[0][1]
                self.assertGreaterEqual(restored,10)
                self.exchange(sock,bytes.fromhex('4b02000000000800'))
                time.sleep(1.05)
                self.exchange(sock,action(target['wire_id'],c['x'],c['y']))
                for _ in range(16):
                    if struct.pack('<IB',target['wire_id'],11) in receive(sock): break
                else: self.fail('purchase/use was not followed by a fireball impact')
                self.assertEqual(values()[0][1],restored-10)
                # A second quote refills the MP stack. Drain without interpreting
                # its reply, then reconnect and retry the old request.
                self.exchange(sock,target_action(2,npc['wire_id']),body_request('포션 구입'))
                offered = self.exchange(sock,struct.pack('<II',0x32c,npc['wire_id']))
                quote = next(w for w in offered if w[5:9]==b'SHOP')
                stock = struct.unpack_from('<I',quote,5+52)[0]
                lost = buy_wire(stock,1,npc['wire_id'],definition=193)
                sock.sendall(frame(b'#',lost)); sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536): pass
            before = values()
            self.assertEqual((before[0][0],before[1][1],before[2]), (395,2,2))
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);receive(sock);self.enter(sock)
                self.exchange(sock,lost)
                self.assertEqual(values(),before)

    def test_james_native_loot_cancel_fragmented_sale_and_lost_reply_reconnect(self):
        from test_client_loot_shop import LootHarness
        from native_codec import OBJ
        c=self.store.claim_grant(self.character['id'])
        c=place_for_npc(self.store,c['id'],'K07/general_store')
        npc=next(n for n in self.store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/general_store')
        result=subprocess.run([str(self.binary),'migrate-campaign-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=100')
            for slot,definition in ((2,2031),(3,2054)):
                db.execute('INSERT INTO items VALUES(?,?,?,1,0,?,0,?)',
                    (100000198+slot,c['id'],definition,slot,f'loot-tcp:{slot}'))
        def saved():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT gold FROM characters').fetchone()[0],
                    db.execute('SELECT definition_id FROM items WHERE definition_id IN (2031,2054) ORDER BY definition_id').fetchall(),
                    db.execute('SELECT definition_id,unit_price FROM trade_receipts ORDER BY rowid').fetchall())
        with self.server(level=9):
            self.assertTrue(self.ready['client_features']['loot_shop'])
            with socket.create_connection(self.address,timeout=3) as sock:
                session=struct.unpack_from('<I',receive(sock),6)[0]
                sock.sendall(LOGIN);receive(sock);entry=self.enter(sock)
                h=LootHarness(session_id=session)
                h.identity(c['object_id'],npc['wire_id']);h.c.call(0x4c2b00,0x58dd1c,[OBJ])
                # Python v21 intentionally rejects the newer loot definitions;
                # retain the pre-insert actor and read its temporary item rows.
                with self.store.connect() as db:
                    saved_actor=dict(c,items=[dict(row) for row in db.execute(
                        'SELECT * FROM items WHERE owner_id=? ORDER BY container,slot',(c['id'],))])
                self.native_saved_player(h,entry,saved_actor)
                self.assertEqual(bytes(h.c.uc.mem_read(h.loot+0x9e,1)),b'\xff')
                for wire in entry:
                    if wire[5:9]==b'SHOP':h.feed(wire)
                for cancel in (True,False):
                    opened=self.exchange(sock,target_action(2,npc['wire_id']))
                    self.assertTrue(any('전리품 판매'.encode('cp949') in w for w in opened))
                    self.exchange(sock,body_request('전리품 판매'));h.open_sale()
                    for wire in self.exchange(sock,h.requests[-1]):h.feed(wire)
                    h.select()
                    if cancel:h.c.call(0x4287f0,h.ui)
                    else:h.confirm()
                    request=h.requests[-1]
                    reply=self.exchange(sock,request,request,fragmented=True)
                    for wire in reply[:3]:h.feed(wire)
                    self.assertEqual(h.phase(),0)
                    self.assertEqual(saved()[0],100 if cancel else 107)
                    self.assertEqual(bool(h.c.get(h.player_bag+8)),cancel)
                    self.exchange(sock,struct.pack('<I',0x383))
                self.exchange(sock,target_action(2,npc['wire_id']),body_request('전리품 판매'))
                offer=self.exchange(sock,struct.pack('<II',0x32c,npc['wire_id']))
                quote=next(w for w in offer if w[5:9]==b'SHOP')
                epoch=struct.unpack_from('<I',quote,5+28)[0]
                lost=sell_wire(100000201,epoch,npc['wire_id'],definition=2054)
                sock.sendall(frame(b'#',lost));sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            self.assertEqual(saved(),(132,[],[(2031,7),(2054,25)]))
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);receive(sock);self.enter(sock)
                self.exchange(sock,lost,request,fragmented=True)
                self.assertEqual(saved(),(132,[],[(2031,7),(2054,25)]))

    def test_city_supply_travel_fragmented_purchase_lost_reply_and_restart(self):
        self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            db.execute("UPDATE characters SET gold=500,map='M07',x=6887,y=7031")
        def saved():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT gold FROM characters').fetchone()[0],
                        db.execute('SELECT quantity FROM items WHERE definition_id=193').fetchall(),
                        db.execute('SELECT npc_key,definition_id,unit_price FROM trade_receipts ORDER BY rowid').fetchall())
        @contextmanager
        def connected():
            # Python's v21 item allowlist intentionally cannot decode new MP items.
            # The selection packet also changes with the saved map/position.
            # Check its framing/type; inventory/gold/receipts and position are
            # checked independently through SQLite after reconnect and restart.
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN)
                listed=receive(sock)
                self.assertEqual(listed[:1],b'#')
                self.assertEqual(struct.unpack_from('<IH',listed,5),(0x1201,5))
                yield sock
        identities = {}
        with self.server(level=9):
            with connected() as sock:
                self.enter(sock)
                for city,key,x,y in (('M07','M07/karim',6887,7031),('I09','I09/drugseller',5360,7120)):
                    if city=='I09':
                        self.exchange(sock,chat('travel i09'),READY,fragmented=True)
                        self.exchange(sock,chat(f'tp {x} {y}'),READY)
                    with closing(sqlite3.connect(self.path)) as db:
                        npc=db.execute('SELECT wire_id FROM npc_instances WHERE owner_id=1 AND npc_key=?',(key,)).fetchone()[0]
                    identities[key]=npc
                    if city=='M07':
                        with closing(sqlite3.connect(self.path)) as db:
                            identities['M07/yahya']=db.execute("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'").fetchone()[0]
                    opened=self.exchange(sock,target_action(2,npc,x,y),body_request('포션 구입'))
                    self.assertTrue(any(b'DoBuy();' in wire for wire in opened))
                    offer=self.exchange(sock,struct.pack('<II',0x32c,npc))
                    record=next(w for w in offer if w[5:9]==b'SHOP')
                    self.assertEqual(struct.unpack_from('<H',record,9)[0],3)
                    stock=struct.unpack_from('<I',record,5+52)[0]
                    request=buy_wire(stock,1,npc,definition=193)
                    if city=='M07':
                        self.exchange(sock,request,request,fragmented=True)
                        self.assertEqual(saved()[0],465)
                        self.exchange(sock,struct.pack('<I',0x383))
                    else:
                        sock.sendall(frame(b'#',request));sock.shutdown(socket.SHUT_WR)
                        while sock.recv(65536):pass
            expected=(430,[(2,)],[('M07/karim',193,35),('I09/drugseller',193,35)])
            self.assertEqual(saved(),expected)
            with connected() as sock:
                self.enter(sock);self.exchange(sock,request,request,fragmented=True)
                self.assertEqual(saved(),expected)
        with self.server(level=9), connected() as sock:
            self.enter(sock);self.assertEqual(saved(),expected)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(dict(db.execute("SELECT npc_key,wire_id FROM npc_instances WHERE map IN ('I09','M07')")),identities)
                self.assertEqual(db.execute('SELECT map,x,y FROM characters WHERE id=1').fetchone(),('I09',5360,7120))

    def test_equipment_native_sale_cancel_lost_reply_reconnect_and_restart(self):
        from test_equipment_sale import EquipmentHarness
        from native_codec import OBJ
        for definition,price,key,sale in ((59,75,'스틸레토우 구입 (75골드)',30),
                                         (91,4000,'플레이트 메일4000G 구입',1000)):
            with self.subTest(definition=definition):
                self.setUp()
                self.store.claim_grant(self.character['id'])
                with self.store.connect() as db:
                    db.execute("UPDATE characters SET gold=5000,map='M07',x=6323,y=6935")
                def saved():
                    with closing(sqlite3.connect(self.path)) as db:
                        return (db.execute('SELECT gold FROM characters').fetchone()[0],
                            db.execute('SELECT wire_id,quantity,container,slot FROM items WHERE definition_id=?',(definition,)).fetchall(),
                            db.execute('SELECT verb,definition_id,unit_price FROM trade_receipts ORDER BY rowid').fetchall())
                @contextmanager
                def connected():
                    with socket.create_connection(self.address,timeout=3) as sock:
                        session=struct.unpack_from('<I',receive(sock),6)[0]
                        sock.sendall(LOGIN);receive(sock)
                        yield sock,session
                with self.server(level=12):
                    self.assertTrue(self.ready['client_features']['equipment_sale'])
                    with connected() as (sock,_):
                        self.enter(sock)
                        with self.store.connect() as db:
                            npc=db.execute("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'").fetchone()[0]
                        self.exchange(sock,target_action(2,npc,6323,6935))
                        body=self.exchange(sock,body_request(key))
                        purchase=intent_request(token_from_body(b''.join(body)))
                        self.exchange(sock,purchase,purchase,fragmented=True)
                        self.assertEqual(saved()[0],5000-price)
                    item_id=saved()[1][0][0]
                    with connected() as (sock,session):
                        entry=self.enter(sock)
                        h=EquipmentHarness(definition,item_id,session)
                        h.identity(self.character['object_id'],npc)
                        h.c.call(0x4c2b00,0x58dd1c,[OBJ])
                        self.native_saved_player(h,entry)
                        self.assertEqual(h.c.get(h.item+0x48),item_id)
                        self.assertEqual(bytes(h.c.uc.mem_read(h.item+0x9e,1)),b'\xff')
                        for wire in entry:
                            if wire[5:9]==b'SHOP':h.feed(wire)
                        for cancelled in (True,False):
                            opening=self.exchange(sock,target_action(2,npc,6323,6935))
                            self.assertTrue(any('장비 판매'.encode('cp949') in w for w in opening))
                            self.exchange(sock,body_request('장비 판매'));h.open_sale()
                            for wire in self.exchange(sock,h.requests[-1],fragmented=True):h.feed(wire)
                            h.select()
                            if cancelled:h.c.call(0x4287f0,h.ui)
                            else:h.confirm()
                            request=h.requests[-1]
                            if cancelled:
                                before=saved();reply=self.exchange(sock,request,request,fragmented=True)
                                for wire in reply[:3]:h.feed(wire)
                                self.assertEqual(h.phase(),0);self.assertEqual(saved(),before)
                                self.exchange(sock,struct.pack('<I',0x383))
                            else:
                                sock.sendall(frame(b'#',request));sock.shutdown(socket.SHUT_WR)
                                while sock.recv(65536):pass
                    expected=(5000-price+sale,[],[('buy',definition,price),('sell',definition,sale)])
                    self.assertEqual(saved(),expected)
                    with connected() as (sock,_):
                        self.enter(sock);self.exchange(sock,request,request,purchase,fragmented=True)
                        self.assertEqual(saved(),expected)
                with self.server(level=12),connected() as (sock,_):
                    self.enter(sock);self.exchange(sock,request,fragmented=True)
                    self.assertEqual(saved(),expected)

    def test_stiletto_native_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(59,75,"스틸레토우 구입 (75골드)",100)

    def test_short_sword_native_purchase_lost_reply_equip_and_server_restart(self):
        from arcane.skill_rules import EXPERIENCE
        self.exercise_sword_tcp(58,115,"쇼트 소드 구입 (115골드, 힘10/검술5)",EXPERIENCE[5])

    def test_two_handed_sword_native_purchase_lost_reply_equip_and_server_restart(self):
        from arcane.skill_rules import EXPERIENCE
        self.exercise_sword_tcp(60,969,"투핸드 소드 구입 (969골드, 힘58/검술51)",EXPERIENCE[51],58,3)

    def test_battle_axe_native_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(10,130,'도끼130G 구입',100,15,6,knowledge=4)

    def test_chain_axe_native_purchase_lost_reply_equip_and_server_restart(self):
        from arcane.skill_rules import EXPERIENCE
        self.exercise_sword_tcp(11,844,'도끼844G 구입',EXPERIENCE[55],54,6,knowledge=4)

    def test_hammer_native_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(18,90,'둔기90G 구입',100,15,1,knowledge=5)

    def test_breaker_native_purchase_lost_reply_equip_and_server_restart(self):
        from arcane.skill_rules import EXPERIENCE
        self.exercise_sword_tcp(16,1103,'둔기1103G 구입',EXPERIENCE[61],63,1,knowledge=5)

    def test_staff_native_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(23,300,'둔기300G 구입',100,15,1,knowledge=5)

    def test_spear_native_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(44,182,'창182G 구입',100,15,7,knowledge=15)

    def test_halberd_native_purchase_lost_reply_equip_and_server_restart(self):
        from arcane.skill_rules import EXPERIENCE
        self.exercise_sword_tcp(43,1098,'창1098G 구입',EXPERIENCE[61],56,7,knowledge=15)

    def test_studded_armor_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(87,380,'스튜드상의380G 구입',100,30,slot=4,runtime_level=10)

    def test_chain_mail_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(88,1328,'체인 메일1328G 구입',100,46,slot=4,runtime_level=10)

    def test_chain_helm_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(82,120,'체인 헬름120G 구입',100,32,slot=15,runtime_level=10)

    def test_chain_leggings_purchase_boots_removal_and_server_restart(self):
        self.exercise_sword_tcp(94,516,'체인 레깅516G 구입',100,40,slot=3,runtime_level=10)


    def test_heavy_armor_native_purchase_equip_lost_reply_and_restart(self):
        from test_leather_armor import HEAVY
        for definition in (83,89,95,101,84,90,96,102,85,91,97,103):
            with self.subTest(definition=definition):
                # A fresh disposable store for each item: one product per transaction.
                self.setUp()
                name,strength,slot,price=HEAVY[definition]
                label='플레이트장갑' if definition==103 else name
                self.exercise_sword_tcp(definition,price,f'{label}{price}G 구입',100,strength,slot=slot,runtime_level=11)

    def test_partial_stack_disconnect_lost_reply_replay_and_restart(self):
        self.store.claim_grant(self.character['id'])
        player=self.character['object_id']
        def saved():
            with closing(sqlite3.connect(self.path)) as db:
                return db.execute('SELECT wire_id,quantity,container,slot FROM items WHERE definition_id=191 ORDER BY wire_id').fetchall()
        def original():
            return next(i for i in self.store.get(0)['items'] if i['definition_id']==191 and i['container']==0)
        def pick(sock):
            item=original()
            replies=self.exchange(sock,pickup(item,player,2),fragmented=True)
            marker=struct.pack('<IB',player,0x20)
            joined=b''.join(replies)
            pos=joined.find(marker);self.assertGreaterEqual(pos,0)
            old,fresh,definition,count,owner=struct.unpack_from('<5I',joined,pos+5)
            self.assertEqual((old,definition,count,owner),(item['wire_id'],191,2,player))
            self.assertNotEqual(old,fresh)
            return item,dict(item,wire_id=fresh,quantity=2)
        def eof(sock):
            sock.shutdown(socket.SHUT_WR)
            while sock.recv(65536):pass
        with self.server(level=11):
            self.assertTrue(self.ready['client_features']['stack_transfers'])
            before=saved()
            with self.connection() as sock:
                self.enter(sock);source,cancelled=pick(sock)
                replies=self.exchange(sock,struct.pack('<IBI',0x229,0,source['wire_id']),fragmented=True)
                self.assertIn(struct.pack('<IBI',player,0x22,cancelled['wire_id']),b''.join(replies))
                self.assertEqual(saved(),before)
                _,abandoned=pick(sock);eof(sock)
            self.assertEqual(saved(),before)
            with self.connection() as sock:
                self.enter(sock);source,held=pick(sock)
                self.assertNotEqual(held['wire_id'],abandoned['wire_id'])
                placement=place(held,2,20,0,source['wire_id'],0)
                sock.sendall(frame(b'#',placement));eof(sock)
            committed=saved()
            self.assertEqual(sorted(committed),sorted([(source['wire_id'],3,0,source['slot']),(held['wire_id'],2,2,20)]))
            with self.connection() as sock:
                self.enter(sock);self.exchange(sock,placement,placement,fragmented=True)
                self.assertEqual(saved(),committed)
        with self.server(level=11),self.connection() as sock:
            self.enter(sock);self.assertEqual(saved(),committed)

    def test_short_bow_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(30,75,'활75G 구입',100,10,knowledge=6,runtime_level=11)

    def test_crossbow_purchase_lost_reply_equip_and_server_restart(self):
        self.exercise_sword_tcp(32,120,'활120G 구입',100,15,knowledge=6,runtime_level=11)

    def test_ammunition_purchase_lost_reply_refill_and_reconnect(self):
        self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            db.execute("UPDATE characters SET gold=100,map='M07',x=6323,y=6935")
        def saved():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT gold FROM characters').fetchone()[0],
                        db.execute('SELECT wire_id,quantity FROM items WHERE definition_id=70').fetchall(),
                        db.execute('SELECT count(*) FROM trade_receipts').fetchone()[0])
        with self.server(level=11):
            self.assertTrue(self.ready['client_features']['archery'])
            for count in (1,2):
                with self.connection() as sock:
                    self.enter(sock)
                    with self.store.connect() as db:
                        npc=db.execute("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'").fetchone()[0]
                    self.exchange(sock,target_action(2,npc,6323,6935))
                    wire=intent_request(token_from_body(b''.join(self.exchange(sock,body_request('화살20개 20G')))))
                    sock.sendall(frame(b'#',wire));sock.shutdown(socket.SHUT_WR)
                    while sock.recv(65536):pass
                committed=saved()
                self.assertEqual((committed[0],committed[1][0][1],committed[2]),(100-count*20,count*20,count))
                with self.connection() as sock:
                    self.enter(sock);self.exchange(sock,wire,wire,fragmented=True)
                    self.assertEqual(saved(),committed)
        with self.server(level=11),self.connection() as sock:
            self.enter(sock);self.assertEqual(saved(),committed)

    def test_player_bow_fragmented_launch_hit_and_disconnect_no_replay(self):
        from test_archery import controls
        self.store.claim_grant(self.character['id'])
        targets=self.store.ensure_encounters(self.character['id'],'K07')
        target=next(t for t in targets if t['spawn_key']=='K07/fowl/01')
        with self.server(level=11):pass # Migrate the disposable fixture before adding modern items.
        with self.store.connect() as db:
            db.execute('UPDATE characters SET x=4208,y=3696,z=0,battle_mode=1')
            db.execute('UPDATE encounters SET x=4240,y=3696,z=0 WHERE wire_id=?',(target['wire_id'],))
            db.execute("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=? WHERE wire_id<>?",(int(time.time()*1000)+60000,target['wire_id']))
            db.execute("INSERT INTO items VALUES(140000080,1,30,1,1,16,255,'local_yahya_bow30_v1')")
            db.execute("INSERT INTO items VALUES(140000081,1,70,2,0,2,255,'local_yahya_arrow_v1')")
            db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=6')
        @contextmanager
        def connected():
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN);raw=receive(sock)
                self.assertEqual(raw[:1],b'#')
                self.assertEqual(struct.unpack_from('<IH',raw,5),(0x1201,5))
                yield sock
        def saved():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT quantity FROM items WHERE wire_id=140000081').fetchone(),
                        db.execute('SELECT hp FROM encounters WHERE wire_id=?',(target['wire_id'],)).fetchone()[0],
                        db.execute('SELECT experience FROM knowledge_progress WHERE knowledge_id=6').fetchone()[0])
        with self.server(level=11):
            with connected() as sock:
                self.enter(sock);time.sleep(1.05)
                action=target_action(1,target['wire_id'],4208,3696)
                replies=self.exchange(sock,action,action,fragmented=True)
                observed=controls([f.hex() for f in replies])
                deadline=time.monotonic()+4
                while not any(r[2]==3 for r in observed):
                    self.assertLess(time.monotonic(),deadline,'bow impact did not retire')
                    observed.extend(controls([receive(sock).hex()]))
                self.assertEqual([r[2] for r in observed],[1,3])
                committed=saved();self.assertEqual(committed[0],(1,))
                self.assertLess(committed[1],40);self.assertEqual(committed[2],170)
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            with connected() as sock:
                self.enter(sock);time.sleep(.7);self.exchange(sock,READY,READY)
                self.assertEqual(saved(),committed)
        with self.server(level=11),connected() as sock:
            self.enter(sock);self.assertEqual(saved(),committed)

    def exercise_sword_tcp(self,definition,price,key,xp,strength=None,race=None,knowledge=18,slot=16,runtime_level=9):
        self.store.claim_grant(self.character['id'])
        wallet=max(500,price+100)
        with self.store.connect() as db:
            db.execute("UPDATE characters SET gold=?,map='M07',x=6323,y=6935",(wallet,))
            db.execute("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=?",(xp,knowledge))
            if strength is not None:
                from arcane.skill_rules import POINTS
                db.execute('UPDATE base_stat_progress SET str_points=?',(POINTS[strength],))
            if race is not None:
                appearance=json.loads(db.execute('SELECT appearance FROM characters').fetchone()[0])
                appearance[10]=race
                db.execute('UPDATE characters SET appearance=?',(json.dumps(appearance),))
        @contextmanager
        def connected():
            with socket.create_connection(self.address,timeout=3) as sock:
                receive(sock);sock.sendall(LOGIN)
                raw=receive(sock)
                self.assertEqual(raw[:1],b'#');self.assertEqual(struct.unpack_from('<IH',raw,5),(0x1201,5))
                yield sock
        def saved():
            with closing(sqlite3.connect(self.path)) as db:
                return (db.execute('SELECT gold FROM characters').fetchone()[0],
                        db.execute('SELECT wire_id,quantity,container,slot FROM items WHERE definition_id=?',(definition,)).fetchall(),
                        db.execute('SELECT npc_key,definition_id,unit_price,gold_delta FROM trade_receipts').fetchall())
        with self.server(level=runtime_level):
            with connected() as sock:
                self.enter(sock)
                with closing(sqlite3.connect(self.path)) as db:
                    npc=db.execute("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'").fetchone()[0]
                self.exchange(sock,target_action(2,npc,6323,6935),fragmented=True)
                body=self.exchange(sock,body_request(key))
                request=intent_request(token_from_body(b''.join(body)))
                self.assertEqual(saved()[0],wallet)
                # Server commits while the caller discards the whole reply.
                sock.sendall(frame(b'#',request));sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass
            gold,items,receipts=saved()
            self.assertEqual(gold,wallet-price);self.assertEqual(len(items),1)
            self.assertEqual(receipts,[('M07/yahya',definition,price,-price)])
            item=dict(wire_id=items[0][0],definition_id=definition,quantity=1)
            with connected() as sock:
                self.enter(sock);before=saved()
                self.exchange(sock,request,request,fragmented=True);self.assertEqual(saved(),before)
                if slot==3:
                    with closing(sqlite3.connect(self.path)) as db:
                        boot_id=db.execute('SELECT wire_id FROM items WHERE definition_id=108').fetchone()[0]
                    boots=dict(wire_id=boot_id,definition_id=108,quantity=1)
                    # Original equipped-item drags use source3/operation1;
                    # source1 describes a bag drag and must be rejected here.
                    self.exchange(sock,pickup(boots,self.character['object_id']),place(boots,0,41,3,operation=1),fragmented=True)
                    with closing(sqlite3.connect(self.path)) as db:
                        self.assertEqual(db.execute('SELECT container FROM items WHERE wire_id=?',(boot_id,)).fetchone(),(0,))
                self.exchange(sock,pickup(item,self.character['object_id']),place(item,1,slot,1),fragmented=True)
                self.assertEqual(saved()[1],[(item['wire_id'],1,1,slot)])
        with self.server(level=runtime_level), connected() as sock:
            self.enter(sock);before=saved()
            self.assertEqual(before,(wallet-price,[(item['wire_id'],1,1,slot)],[('M07/yahya',definition,price,-price)]))
            self.exchange(sock,request,fragmented=True);self.assertEqual(saved(),before)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'").fetchone()[0],npc)

    def test_enter_sql_failure_releases_claim_and_preserves_grant(self):
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_npc AFTER INSERT ON npc_instances BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.server(), self.connection() as sock:
            sock.sendall(frame(b'#',SELECT))
            self.assertEqual(sock.recv(1),b'')
            granted = self.store.get(0)
            self.assertEqual(len([i for i in granted['items'] if i['definition_id']==191]),1)
            with self.store.connect() as db: db.execute('DROP TRIGGER reject_npc')
            with self.connection() as again: self.enter(again)
            self.assertEqual(self.store.get(0)['revision'],granted['revision'])

    def test_creation_conflict_can_retry_but_sql_failure_is_fatal(self):
        with self.server(), self.connection() as sock:
            for payload in (creation(slot=1,name='연결검사'),creation(name='다른이름')):
                self.assertEqual(len(self.exchange(sock,payload)),1)
            self.exchange(sock,creation(slot=1,name='성공'))
            before = self.snapshot()
            with self.store.connect() as db:
                db.execute("CREATE TRIGGER reject_new AFTER INSERT ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
            sock.sendall(frame(b'#',creation(slot=2,name='실패')))
            self.assertEqual(sock.recv(1),b'')
            self.assertEqual(self.snapshot(),before)

    def test_reset_after_purchase_commit_loses_reply_without_duplicate_charge(self):
        c = self.store.claim_grant(self.character['id'])
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
            db.execute('UPDATE items SET quantity=2 WHERE owner_id=? AND definition_id=191',(c['id'],))
        place_for_npc(self.store,c['id'],'K07/pharmacist')
        with self.server(), self.connection() as sock:
            self.enter(sock)
            npc = next(n for n in self.store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/pharmacist')['wire_id']
            self.exchange(sock,target_action(2,npc),body_request('포션 구입'))
            offer = self.exchange(sock,struct.pack('<II',0x32c,npc))
            record = next(RECORD.unpack(f[5:]) for f in offer if f[5:9]==b'SHOP')
            request = buy_wire(record[10],2,npc)
            sock.sendall(frame(b'#',request))
            deadline = time.monotonic()+3
            while self.store.get(0)['gold'] == 500 and time.monotonic()<deadline: time.sleep(.01)
            self.assertEqual(self.store.get(0)['gold'],450)
            before = self.snapshot()
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('HH' if os.name=='nt' else 'ii',1,0))
            sock.close()
            with self.connection() as again:
                deadline = time.monotonic()+3
                while True:
                    out = self.exchange(again,SELECT)
                    if out != [status('이미 접속 중인 캐릭터입니다.')]: break
                    self.assertLess(time.monotonic(),deadline)
                    time.sleep(.02)
                self.exchange(again,READY,request)
            self.assertEqual(self.snapshot(),before)

    def test_shutdown_joins_live_world_and_releases_save_lease(self):
        with self.server() as p:
            with self.connection() as sock:
                self.enter(sock)
                with self.assertRaises(SaveError):
                    with SaveLease(self.path): pass
                p.stdin.write('shutdown\n'); p.stdin.flush()
                self.assertEqual(sock.recv(1),b'')
                p.wait(timeout=5)
        with SaveLease(self.path): pass

    def test_unknown_world_opcodes_are_bounded_and_use_world_messages(self):
        with self.server(), self.connection() as sock:
            self.enter(sock)
            payloads = [struct.pack('<I',0x9000+n) for n in range(70)]
            out = self.exchange(sock,*payloads,*payloads)
            self.assertEqual(len(out),64)
            self.assertTrue(all(struct.unpack_from('<I',f,5)[0]==0x1203 for f in out))

    def test_world_start_migrates_legacy_before_accepting_and_reports_backups(self):
        with self.store.connect() as db:
            db.execute('DROP TABLE corpses')
            db.execute('PRAGMA user_version=6')
        original = self.path.read_bytes()
        with self.server():
            startup=self.ready['startup']
            self.assertEqual(startup['migration']['from_version'],6)
            self.assertTrue(Path(startup['migration']['backup']).is_file())
            self.assertTrue(Path(startup['backup']).is_file())
            with closing(sqlite3.connect(startup['migration']['backup'])) as backup:
                self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],6)
            with self.connection() as sock: self.enter(sock)
        self.assertNotEqual(self.path.read_bytes(),original)
        self.assertEqual(self.store.get(0)['name'],'연결검사')

