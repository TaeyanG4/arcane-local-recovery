"""Durable Batch04 encounters, kill claims and pending loot on temporary DBs."""
import copy
from contextlib import closing
from pathlib import Path
import socket
import sqlite3
import struct
import tempfile
import unittest

from arcane.character_store import CharacterStore, SaveError
from arcane.local_world import LocalWorld
from test_local_world import APPEARANCE, target_action
from test_local_login import LOGIN_WIRE, receive_wire
from arcane.local_probe import create_server
from arcane.arcane_protocol import frame
from arcane.world_protocol import live_item_add

READY=struct.pack('<IH',0x370,0xffff)


class CombatStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'combat.sqlite3'
        self.store=CharacterStore(self.path)
        self.character=self.store.create(0,'Combat',APPEARANCE)
        self.rows=self.store.ensure_encounters(self.character['id'],'K07')

    def weaken(self,row,hp=5):
        with self.store.connect() as db:
            db.execute('UPDATE encounters SET hp=? WHERE wire_id=?',(hp,row['wire_id']))
        return self.store.load_encounters(self.character['id'],'K07')

    def test_three_targets_are_independent_and_one_kill_has_one_claim(self):
        c=self.character; first,second,rat=self.rows
        self.assertEqual([row['definition_id'] for row in self.rows],[205,205,209])
        self.weaken(first)
        c,dead,damage,item,collapse=self.store.resolve_attack(c['id'],c['revision'],
            first['wire_id'],first['revision'],1_000_000)
        self.assertEqual((dead['state'],dead['hp'],damage,collapse),('cooldown',0,7,False))
        self.assertEqual((c['experience'],c['kills'],item),(10,1,None))
        corpse=self.store.load_corpses(c['id'],'K07',1_000_000)[0]
        loot=self.store.corpse_item(corpse)
        self.assertEqual((loot['definition_id'],loot['quantity']),(135,1))
        self.assertNotIn(loot['wire_id'],[row['wire_id'] for row in c['items']])
        self.assertEqual([(r['wire_id'],r['hp']) for r in self.store.load_encounters(c['id'],'K07')[1:]],
                         [(second['wire_id'],40),(rat['wire_id'],32)])
        with self.assertRaises(SaveError):
            self.store.resolve_attack(c['id'],c['revision'],first['wire_id'],dead['revision'],1_000_001)
        with self.store.connect() as db:
            claims=db.execute('SELECT loot_state,item_wire_id FROM kill_claims').fetchall()
            self.assertEqual([(x[0],x[1]) for x in claims],[('pending',None)])
        self.assertEqual(self.store.get(0)['kills'],1)

    def test_two_character_encounters_use_distinct_shared_ids(self):
        other=self.store.create(1,'OtherFighter',APPEARANCE)
        other_rows=self.store.ensure_encounters(other['id'],'K07')
        all_ids={row['wire_id'] for row in self.rows+other_rows}
        self.assertEqual(len(all_ids),6)
        self.assertEqual(self.store.ensure_encounters(self.character['id'],'K07'),self.rows)
        self.assertEqual(self.store.ensure_encounters(other['id'],'K07'),other_rows)

    def test_rat_kill_has_experience_but_no_chicken_meat(self):
        c=self.character; rat=self.rows[2]; self.weaken(rat)
        c,dead,_,item,_=self.store.resolve_attack(c['id'],c['revision'],rat['wire_id'],
                                                   rat['revision'],1_000_000)
        self.assertIsNone(item)
        self.assertEqual((c['kills'],c['experience'],dead['state']),(1,10,'cooldown'))
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'none')
        self.assertFalse(any(row['definition_id']==135 for row in c['items']))

    def test_stale_second_writer_cannot_repeat_kill_reward(self):
        c=self.character; first=self.rows[0]; self.weaken(first)
        second_store=CharacterStore(self.path)
        old_character=second_store.get(0)
        old_target=second_store.load_encounters(c['id'],'K07')[0]
        committed,_,_,_,_=self.store.resolve_attack(c['id'],c['revision'],first['wire_id'],
                                                       first['revision'],1_000_000)
        with self.assertRaises(SaveError):
            second_store.resolve_attack(c['id'],old_character['revision'],old_target['wire_id'],
                                        old_target['revision'],1_000_000)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM kill_claims').fetchone()[0],1)
        self.assertEqual(committed['kills'],1)

    def test_full_bag_corpse_waits_for_manual_transfer_after_space_is_freed(self):
        c=self.character; first=self.rows[0]
        with self.store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,c['id'],135,1,0,slot,0))
        self.weaken(first)
        c,dead,_,item,_=self.store.resolve_attack(c['id'],c['revision'],first['wire_id'],
                                                   first['revision'],1_000_000)
        self.assertIsNone(item)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'pending')
        moved=self.store.move_item(c['id'],c['revision'],110_000_001,(0,1),(2,20))
        drained,grants=self.store.materialize_pending_loot(c['id'],moved['revision'])
        self.assertEqual(grants,[])
        corpse=self.store.load_corpses(c['id'],'K07',1_000_001)[0]
        drained=self.store.take_corpse_item(c['id'],moved['revision'],corpse['wire_id'],
                    corpse['loot_wire_id'],0,0,1_000_001)
        item=next(row for row in drained['items'] if row['wire_id']==corpse['loot_wire_id'])
        self.assertEqual((item['slot'],item['quantity']),(1,1))
        self.assertEqual(sum(row['definition_id']==135 for row in drained['items']),42)
        _,again=self.store.materialize_pending_loot(c['id'],drained['revision'])
        self.assertEqual(again,[])

    def test_sql_abort_rolls_back_hp_kill_claim_loot_and_allocator(self):
        c=self.character; first=self.rows[0]; self.weaken(first)
        before_c=copy.deepcopy(self.store.get(0))
        before_row=self.store.load_encounters(c['id'],'K07')[0]
        with self.store.connect() as db:
            before_next=db.execute('SELECT next_item_id FROM item_allocator').fetchone()[0]
            db.execute("CREATE TRIGGER abort_loot BEFORE INSERT ON corpses BEGIN SELECT RAISE(ABORT,'test'); END")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.resolve_attack(c['id'],c['revision'],first['wire_id'],first['revision'],1_000_000)
        finally:
            with self.store.connect() as db:db.execute('DROP TRIGGER abort_loot')
        self.assertEqual(self.store.get(0),before_c)
        self.assertEqual(self.store.load_encounters(c['id'],'K07')[0],before_row)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM kill_claims').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT next_item_id FROM item_allocator').fetchone()[0],before_next)

    def test_respawn_changes_id_once_and_rejects_stale_attack(self):
        c=self.character; first=self.rows[0]; self.weaken(first)
        c,dead,_,_,_=self.store.resolve_attack(c['id'],c['revision'],first['wire_id'],
                                                 first['revision'],1_000_000)
        with self.assertRaises(SaveError):
            self.store.respawn_encounter(c['id'],dead['spawn_key'],1,1_008_000,1_007_999)
        fresh=self.store.respawn_encounter(c['id'],dead['spawn_key'],1,1_008_000,1_008_000)
        self.assertEqual((fresh['generation'],fresh['hp'],fresh['state']),(2,40,'alive'))
        self.assertNotEqual(fresh['wire_id'],first['wire_id'])
        with self.assertRaises(SaveError):
            self.store.resolve_attack(c['id'],c['revision'],first['wire_id'],dead['revision'],1_008_001)
        with self.assertRaises(SaveError):
            self.store.respawn_encounter(c['id'],dead['spawn_key'],1,1_008_000,1_008_001)
        self.assertEqual(self.store.get(0)['kills'],1)

    def test_v3_migration_backup_and_rollback_boundary(self):
        with self.store.connect() as db:
            db.execute('DROP TABLE kill_claims')
            db.execute('DROP TABLE encounters')
            db.execute('PRAGMA user_version=3')
        prior=self.store.get(0)
        reopened=CharacterStore(self.path)
        self.assertEqual(reopened.get(0),prior)
        self.assertEqual(reopened.ensure_encounters(prior['id'],'K07')[0]['generation'],1)
        backup=next((self.path.parent/'backups').glob('*.sqlite3'))
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],3)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_v3_migration_failure_leaves_old_version_and_items(self):
        with self.store.connect() as db:
            db.execute('DROP TABLE kill_claims')
            db.execute('DROP TABLE encounters')
            db.execute('CREATE VIEW encounters AS SELECT 1 AS occupied')
            db.execute('PRAGMA user_version=3')
        before=self.store.get(0)
        with self.assertRaises(SaveError):CharacterStore(self.path)
        with self.store.connect() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],3)
            self.assertEqual(db.execute("SELECT type FROM sqlite_master WHERE name='encounters'").fetchone()[0],'view')
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='kill_claims'").fetchone())
        self.assertEqual(self.store.get(0),before)


class CombatWorldTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store=CharacterStore(Path(self.temp.name)/'world.sqlite3')
        c=self.store.create(0,'Fighter',APPEARANCE)
        self.sent=[]; self.logs=[]; self.now=0
        self.world=LocalWorld(c,self.store,self.sent.append,self.logs.append,
                              lambda:self.now,wall_clock=lambda:1000+self.now)
        self.world.enter(); self.world.packet(0x370,READY); self.sent.clear()

    def test_action_coordinates_do_not_teleport_to_target(self):
        target=self.world.target
        c=self.world.character
        self.world.commit(dict(c,x=100,y=100))
        self.world.attack(target['wire_id'],action_position=(target['x'],target['y']))
        self.assertEqual((self.store.get(0)['x'],self.store.get(0)['y']),(100,100))
        self.assertEqual(self.store.load_encounters(c['id'],'K07')[0]['hp'],40)

    def test_offline_cooldown_and_single_respawn_generation(self):
        c=self.world.character; target=self.world.target
        with self.store.connect() as db:
            db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(target['wire_id'],))
        self.world.install_encounters(self.store.load_encounters(c['id'],'K07'))
        self.world.attack(target['wire_id'])
        early=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append,
                         lambda:4,wall_clock=lambda:1004)
        early.enter()
        self.assertNotIn(target['wire_id'],early.targets)
        self.assertIn(target['spawn_key'],early.cooldowns)
        later=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append,
                         lambda:9,wall_clock=lambda:1009)
        later.enter()
        replacement=next(row for row in later.targets.values() if row['spawn_key']==target['spawn_key'])
        self.assertEqual(replacement['generation'],2)
        self.assertNotEqual(replacement['wire_id'],target['wire_id'])
        again=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append,
                         lambda:50,wall_clock=lambda:1050)
        again.enter()
        self.assertIn(replacement['wire_id'],again.targets)
        self.assertEqual(self.store.get(0)['kills'],1)

    def test_pending_loot_waits_during_drag_then_follows_bag_to_quick_move(self):
        c=self.world.character; target=self.world.target
        with self.store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,c['id'],135,1,0,slot,0))
            db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(target['wire_id'],))
        self.world.character.update(self.store.get(0))
        self.world.install_encounters(self.store.load_encounters(c['id'],'K07'))
        self.world.attack(target['wire_id'])
        # A pre-v7 pending claim has no corpse record. Keep migration coverage.
        with self.store.connect() as db:db.execute('DELETE FROM corpses')
        self.sent.clear()
        item_id=110_000_001
        pickup=struct.pack('<IBIIIII',0x23e,0,item_id,item_id,135,1,c['object_id'])
        place=struct.pack('<IBIIBBBB',0x232,0,item_id,0x7fffffff,0,2,20,1)
        self.world.packet(0x23e,pickup)
        self.world.drain_pending_loot()
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'pending')
        self.world.packet(0x232,place)
        self.assertEqual([wire[19] for wire in self.sent],[0x20,0x0e,0x21])
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'materialized')
        self.assertEqual(next(row for row in self.store.get(0)['items']
                              if (row['origin_key'] or '').startswith('kill:'))['slot'],1)

    def test_pending_grant_send_failure_recovers_from_full_snapshot(self):
        c=self.world.character; target=self.world.target
        with self.store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,c['id'],135,1,0,slot,0))
            db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(target['wire_id'],))
        self.world.character.update(self.store.get(0))
        self.world.install_encounters(self.store.load_encounters(c['id'],'K07'))
        self.world.attack(target['wire_id'])
        with self.store.connect() as db:db.execute('DELETE FROM corpses')
        moved=self.store.move_item(c['id'],self.world.character['revision'],110_000_001,(0,1),(2,20))
        self.world.character.update(moved)
        self.world.send=lambda _wire: (_ for _ in ()).throw(ConnectionError('injected'))
        with self.assertRaises(ConnectionError):self.world.drain_pending_loot()
        persisted=self.store.get(0)
        meat=next(row for row in persisted['items'] if (row['origin_key'] or '').startswith('kill:'))
        self.assertEqual(meat['slot'],1)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'materialized')
        reentry=LocalWorld(persisted,CharacterStore(self.store.path),lambda _wire:None,
                           lambda _line:None,lambda:1,wall_clock=lambda:1001)
        reentry.enter()
        self.assertIn(meat['wire_id'],[row['wire_id'] for row in reentry.character['items']])

    def test_move_commit_survives_later_pending_grant_sql_abort(self):
        c=self.world.character; target=self.world.target
        with self.store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,c['id'],135,1,0,slot,0))
            db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(target['wire_id'],))
        self.world.character.update(self.store.get(0))
        self.world.install_encounters(self.store.load_encounters(c['id'],'K07'))
        self.world.attack(target['wire_id'])
        with self.store.connect() as db:db.execute('DELETE FROM corpses')
        pickup=struct.pack('<IBIIIII',0x23e,0,110_000_001,110_000_001,135,1,c['object_id'])
        place=struct.pack('<IBIIBBBB',0x232,0,110_000_001,0x7fffffff,0,2,20,1)
        self.world.packet(0x23e,pickup)
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_pending BEFORE INSERT ON items WHEN NEW.origin_key LIKE 'kill:%' BEGIN SELECT RAISE(ABORT,'test'); END")
        try:
            with self.assertRaises(sqlite3.IntegrityError):self.world.packet(0x232,place)
        finally:
            with self.store.connect() as db:db.execute('DROP TRIGGER abort_pending')
        saved=self.store.get(0)
        self.assertEqual(next(row for row in saved['items'] if row['wire_id']==110_000_001)['container'],2)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'pending')

    def test_collapse_is_committed_before_two_sends_and_ack_does_not_resave(self):
        c=self.world.character
        c['hp']=1; c['battle_mode']=1; self.store.save(c)
        self.world.send=self.sent.append
        self.world.attack(self.world.target['wire_id'])
        saved=self.store.get(0)
        self.assertEqual((saved['map'],saved['x'],saved['y'],saved['hp'],saved['battle_mode']),
                         ('K07',4208,3696,36,0))
        self.assertEqual(self.world.pending['kind'],'committed_return')
        self.assertEqual([struct.unpack_from('<I',wire,5)[0] for wire in self.sent],[0x21f,0x1204])
        revision=saved['revision']
        self.world.packet(0x370,READY)
        self.assertEqual(self.store.get(0)['revision'],revision)

    def test_collapse_send_failure_reconnects_from_safe_saved_state(self):
        for failing_send in (1,2):
            with self.subTest(failing_send=failing_send),tempfile.TemporaryDirectory() as folder:
                store=CharacterStore(Path(folder)/'collapse.sqlite3')
                c=store.create(0,'Collapse',APPEARANCE)
                c['hp']=1; store.save(c)
                attempts=[]
                def send(_wire):
                    attempts.append(1)
                    if len(attempts)==failing_send: raise ConnectionError('injected')
                world=LocalWorld(c,store,send,lambda _line:None,lambda:0,wall_clock=lambda:1000)
                world.send=lambda _wire:None
                world.enter(); world.packet(0x370,READY)
                world.send=send
                with self.assertRaises(ConnectionError):world.attack(world.target['wire_id'])
                saved=store.get(0)
                self.assertEqual((saved['map'],saved['x'],saved['y'],saved['hp']),
                                 ('K07',4208,3696,36))
                recovered=LocalWorld(saved,CharacterStore(store.path),lambda _wire:None,
                                     lambda _line:None,lambda:1,wall_clock=lambda:1001)
                recovered.enter()
                self.assertEqual(recovered.character['hp'],36)
                self.assertEqual(recovered.target['hp'],33)

    def test_last_potion_frees_slot_and_delivers_pending_loot_same_session(self):
        c=self.store.claim_grant(self.world.character['id'])
        potion=next(row for row in c['items'] if row['definition_id']==191)
        with self.store.connect() as db:
            db.execute('UPDATE items SET quantity=1 WHERE wire_id=?',(potion['wire_id'],))
            for slot in range(2,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,c['id'],135,1,0,slot,0))
            db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(self.world.target['wire_id'],))
        c=self.store.get(0); self.world.character.update(c)
        self.world.install_encounters(self.store.load_encounters(c['id'],'K07'))
        self.world.attack(self.world.target['wire_id'])
        with self.store.connect() as db:db.execute('DELETE FROM corpses')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'pending')
        self.world.character['hp']=1; self.store.save(self.world.character)
        self.now+=1; self.sent.clear()
        self.world.use_potion(potion['wire_id'])
        self.assertEqual(len(self.sent),2)
        self.assertIn(b'\x22'+struct.pack('<I',potion['wire_id']),self.sent[0])
        self.assertIn(b'\x21',self.sent[1])
        meat=next(row for row in self.store.get(0)['items'] if row['definition_id']==135 and row['slot']==1)
        self.assertEqual(meat['quantity'],1)


class CombatSessionTests(unittest.TestCase):
    def test_tcp_kill_manual_loot_and_restart_uses_saved_claim(self):
        self.check_tcp_region('K07')

    def test_tcp_l12_kill_manual_loot_and_restart_uses_saved_claim(self):
        self.check_tcp_region('L12')

    def check_tcp_region(self,map_id):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'tcp.sqlite3'; logs=[]; server=None; sockets=[]
            def enter(active):
                sock=socket.create_connection(active.server_address,timeout=3)
                sockets.append(sock); receive_wire(sock)
                sock.sendall(LOGIN_WIRE); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                entry=receive_wire(sock); receive_wire(sock)
                sock.sendall(frame(b'#',READY))
                return sock,entry
            try:
                server=create_server(port=0,logger=logs.append,save_path=path)
                c=server.store.create(0,'TCPFighter',APPEARANCE)
                if map_id=='L12':
                    with server.store.connect() as db:
                        db.execute("UPDATE characters SET map='L12',x=4688,y=3136 WHERE id=?",(c['id'],))
                sock,_=enter(server)
                target=server.store.load_encounters(c['id'],map_id)[0]
                with server.store.connect() as db:
                    db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(target['wire_id'],))
                sock.sendall(frame(b'#',target_action(1,target['wire_id'])))
                response=receive_wire(sock)
                self.assertIn(struct.pack('<IB',target['wire_id'],0x0c),response)
                receive_wire(sock)
                saved=server.store.get(0)
                self.assertFalse(any(row['definition_id']==135 for row in saved['items']))
                corpse=server.store.load_corpses(c['id'],map_id,0)[0]
                loot=corpse['loot_wire_id']
                sock.sendall(frame(b'#',struct.pack('<II',0x32c,corpse['wire_id'])))
                self.assertIn(struct.pack('<IB',corpse['wire_id'],0x46),receive_wire(sock))
                sock.sendall(frame(b'#',struct.pack('<IBIIIII',0x23e,0,loot,loot,135,0,corpse['wire_id'])))
                self.assertEqual(receive_wire(sock)[19],0x20)
                sock.sendall(frame(b'#',struct.pack('<IBIIBBBB',0x232,0,loot,0x7fffffff,0,0,0,1)))
                self.assertEqual(receive_wire(sock)[19],0x0e)
                saved=server.store.get(0)
                meat=next(row for row in saved['items'] if row['definition_id']==135)
                self.assertEqual((saved['kills'],meat['quantity']),(1,1))
                for s in sockets:s.close()
                sockets=[]; server.shutdown(); server.server_close()
                server=create_server(port=0,logger=logs.append,save_path=path)
                _,entry=enter(server)
                self.assertIn(struct.pack('<IHH',meat['wire_id'],135,1),entry)
                self.assertEqual(server.store.get(0)['kills'],1)
                self.assertNotIn(target['wire_id'],[row['wire_id'] for row in
                    server.store.load_encounters(c['id'],map_id) if row['state']=='alive'])
            finally:
                for s in sockets:s.close()
                if server is not None:
                    server.shutdown(); server.server_close()


if __name__=='__main__': unittest.main()
