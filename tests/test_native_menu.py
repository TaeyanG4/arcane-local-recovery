"""Native NPC menu and SetEvent intent regression on disposable local state."""
import re
import socket
import struct
import tempfile
import unittest
from pathlib import Path

from arcane.arcane_protocol import ProtocolError, cstring, frame
from arcane.character_store import BUCKLER_ID, CharacterStore, QUEST_KEY
from arcane.local_probe import Handler, create_server
from arcane.local_world import LocalWorld
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import APPEARANCE, target_action
from arcane.world_protocol import UNASSIGNED_ID, serialize_player

READY=struct.pack('<IH',0x370,0xffff)


def body_request(key,flag=0):
    return struct.pack('<IB',0x226,flag)+cstring(key)


def intent_request(token):
    return struct.pack('<III',0x242,*token)


def token_from_body(wire):
    match=re.search(rb'SetEvent\((\d+),(\d+)\);Exit\(\)',wire)
    if match is None: raise AssertionError('SetEvent callback missing')
    return tuple(int(group) for group in match.groups())


class NativeMenuWorldTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'menu.sqlite3'
        self.store=CharacterStore(self.path)
        character=self.store.create(0,'NativeMenu',APPEARANCE)
        character=self.store.claim_grant(character['id'])
        self.sent=[];self.logs=[];self.now=0.0
        self.world=LocalWorld(character,self.store,self.sent.append,self.logs.append,
                              clock=lambda:self.now,wall_clock=lambda:1000+self.now,
                              native_dialogue=True)
        self.world.enter();self.world.packet(0x370,READY);self.sent.clear()
        self.instructor=next(row['wire_id'] for row in self.world.npc_rows
                             if row['npc_key']=='K07/instructor')

    def rows(self):
        with self.store.connect() as db:
            return tuple(tuple(tuple(row) for row in db.execute(f'SELECT * FROM {name} ORDER BY rowid'))
                         for name in ('characters','items','quest_progress','inventory_grants',
                                      'item_allocator','kill_claims','trade_receipts'))

    def open(self,npc_id=None):
        self.sent.clear()
        self.world.packet(0x231,target_action(2,self.instructor if npc_id is None else npc_id))
        self.assertEqual(len(self.sent),1)
        self.assertIn(struct.pack('<IB',self.instructor if npc_id is None else npc_id,0x2a),self.sent[0])
        self.assertIn(struct.pack('<IB',self.instructor if npc_id is None else npc_id,0x2b),self.sent[0])
        self.assertIn(struct.pack('<IB',self.instructor if npc_id is None else npc_id,0x61),self.sent[0])
        return self.world.native

    def select(self,key):
        self.sent.clear()
        self.world.packet(0x226,body_request(key))
        self.assertTrue(self.sent)
        return token_from_body(self.sent[0])

    def test_accept_commits_only_on_first_intent_and_reopens_next_table(self):
        context=self.open();self.assertEqual(context['action_key'],'임무 수락')
        before=self.rows();revision=self.world.character['revision']
        token=self.select('임무 수락')
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.world.native['phase'],'WAIT_INTENT')
        self.sent.clear();self.world.packet(0x226,body_request('임무 수락'))
        self.assertEqual(self.rows(),before)
        self.assertNotIn(b'SetEvent',self.sent[0])
        self.sent.clear();self.world.packet(0x242,intent_request(token))
        self.assertEqual(self.store.quest_status(self.world.character['id'])[0]['state'],'active')
        self.assertEqual(self.world.character['revision'],revision+1)
        self.assertEqual(self.world.character['gold'],0)
        self.assertEqual(self.world.native['state'],'CLOSING')
        committed=self.rows()
        self.world.packet(0x242,intent_request(token))
        self.assertEqual(self.rows(),committed)
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertIsNone(self.world.native)
        self.assertEqual(self.open()['action_key'],'임무 납품')

    def test_close_first_cached_replay_and_old_epoch_cannot_mutate(self):
        self.open();token=self.select('임무 수락')
        self.world.packet(0x383,struct.pack('<I',0x383))
        before=self.rows()
        self.world.packet(0x242,intent_request(token))
        self.assertEqual(self.rows(),before)
        current=self.open();self.assertNotEqual(current['epoch'],1)
        self.world.packet(0x242,intent_request(token))
        self.assertIs(self.world.native,current)
        new_token=self.select('임무 수락')
        self.assertNotEqual(token,new_token)
        self.world.packet(0x242,intent_request(token))
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.world.native['state'],'OPEN')
        self.world.packet(0x242,intent_request(new_token))
        self.assertEqual(self.store.quest_status(self.world.character['id'])[0]['state'],'active')

    def test_unknown_and_malformed_requests_never_commit(self):
        self.open();before=self.rows()
        for payload in (body_request('#init'),body_request('#close'),body_request('미등록'),
                        body_request('닫기')[:-1]+b'\0'):
            with self.subTest(payload=payload):
                self.sent.clear()
                try: self.world.packet(0x226,payload)
                except ProtocolError: pass
                self.assertEqual(self.rows(),before)
        for payload in (body_request('임무 수락',1),body_request('임무 수락')+b'X',
                        struct.pack('<IB',0x226,0)+b'\x03A\0B'):
            with self.subTest(payload=payload), self.assertRaises(ProtocolError):
                self.world.packet(0x226,payload)
        with self.assertRaises(ProtocolError):
            self.world.packet(0x242,struct.pack('<II',0x242,1))
        with self.assertRaises(ProtocolError):
            self.world.packet(0x383,struct.pack('<II',0x383,0))
        self.assertEqual(self.rows(),before)

    def test_wrong_intent_and_close_ack_timeout(self):
        self.open();token=self.select('임무 수락');before=self.rows()
        self.world.packet(0x242,intent_request((token[0]^1,token[1])))
        self.assertEqual(self.world.native['state'],'OPEN')
        self.assertEqual(self.rows(),before)
        self.world.packet(0x242,intent_request(token))
        self.assertEqual(self.store.quest_status(self.world.character['id'])[0]['state'],'active')
        self.now=6
        before=self.rows();self.sent.clear()
        self.world.tick()
        self.assertEqual(self.rows(),before)
        self.assertIsNone(self.world.native)
        self.assertEqual(self.world.pending['kind'],'committed_return')
        self.assertEqual([struct.unpack_from('<I',wire,5)[0] for wire in self.sent],
                         [0x21f,0x1204])
        self.world.packet(0x242,intent_request(token))
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertFalse(self.world.ready)
        self.world.packet(0x370,READY)
        self.assertTrue(self.world.ready)
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.open()['action_key'],'임무 납품')

    def test_close_ack_at_deadline_precedes_timeout_recovery(self):
        self.open();self.world.close_native()
        self.now=6;self.sent.clear()
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertIsNone(self.world.native)
        self.assertIsNone(self.world.pending)
        self.assertEqual(self.sent,[])

    def test_missing_close_after_movement_recovers_and_can_attack(self):
        from test_local_world import move_action
        self.open();token=self.select('임무 수락')
        self.world.packet(0x231,move_action(x=4224,y=3696,path=[(4280,3700)]))
        self.assertEqual(self.world.native['intent']['state'],'CANCELLED')
        self.now=6
        self.world.packet(0x370,READY)  # Older READY cannot acknowledge recovery.
        self.assertIsNotNone(self.world.pending)
        self.assertFalse(self.world.ready)
        self.world.packet(0x370,READY)
        self.world.packet(0x242,intent_request(token))
        self.assertIsNone(self.store.quest_status(self.world.character['id'])[0])
        self.assertEqual((self.world.character['x'],self.world.character['y']),(4224,3696))
        target=next(iter(self.world.targets.values()))
        self.world.commit(dict(self.world.character,x=target['x'],y=target['y'],battle_mode=1))
        self.world.attack(target['wire_id'])
        self.assertTrue(any('training_hit' in line for line in self.logs))

    def test_revision_changes_cancel_issued_intent(self):
        for change in ('save','heal','position','external'):
            with self.subTest(change=change):
                self.world.native=None
                self.world.character.update(self.store.get(0))
                if change=='heal':
                    self.world.commit(dict(self.world.character,hp=30))
                    self.world.last_heal=self.now
                self.open();token=self.select('임무 수락');before=self.rows()
                if change=='save': self.world.command('!save')
                elif change=='heal':
                    self.now+=11;self.world.tick()
                elif change=='position':
                    c=self.world.character
                    payload=struct.pack('<IBHHHB',0x21c,0,c['x'],c['y'],c['z'],c['battle_mode'])
                    self.world.packet(0x21c,payload)
                else:
                    with self.store.connect() as db:
                        db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',
                                   (self.world.character['id'],))
                self.world.packet(0x242,intent_request(token))
                self.assertIsNone(self.store.quest_status(self.world.character['id'])[0])
                self.assertNotEqual(self.rows(),before)
                self.assertNotEqual(self.world.native['intent']['state'],'ISSUED')
                self.world.packet(0x383,struct.pack('<I',0x383))

    def test_native_turnin_and_reward_reuse_atomic_services(self):
        self.open();token=self.select('임무 수락')
        self.world.packet(0x242,intent_request(token))
        self.world.packet(0x383,struct.pack('<I',0x383))
        owner=self.world.character['id']
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for slot in (2,3,4):
                wire_id=self.store._allocate_wire_id(db)
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,
                    container,slot,color) VALUES(?,?,135,1,0,?,0)''',(wire_id,owner,slot))
            db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',(owner,))
        self.world.publish(self.store.get(0))
        self.assertEqual(self.open()['action_key'],'임무 납품')
        turnin=self.select('임무 납품');revision=self.world.character['revision']
        self.world.packet(0x242,intent_request(turnin))
        self.assertEqual(self.world.character['revision'],revision+1)
        self.assertEqual(self.world.character['gold'],750)
        self.assertEqual(self.store.quest_status(owner)[0]['state'],'completed')
        self.assertEqual(self.store.quest_status(owner)[1],0)
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertEqual(self.open()['action_key'],'버클러 보상')
        reward=self.select('버클러 보상');revision=self.world.character['revision']
        self.world.packet(0x242,intent_request(reward))
        self.assertEqual(self.world.character['revision'],revision+1)
        self.assertTrue(self.store.buckler_reward_claimed(owner))
        self.assertEqual(sum(item['definition_id']==BUCKLER_ID for item in
                             self.world.character['items']),1)
        committed=self.rows()
        self.world.packet(0x242,intent_request(reward))
        self.assertEqual(self.rows(),committed)
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertEqual(self.open()['action_key'],'대거 보상')
        dagger=self.select('대거 보상')
        self.world.packet(0x242,intent_request(dagger))
        self.assertTrue(self.store.dagger_reward_claimed(owner))
        committed=self.rows()
        self.world.packet(0x242,intent_request(dagger))
        self.assertEqual(self.rows(),committed)
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertEqual(self.open()['action_key'],'모험 안내')

    def test_failed_turnin_keeps_rows_and_consumes_issued_token(self):
        self.open();accept=self.select('임무 수락')
        self.world.packet(0x242,intent_request(accept))
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertEqual(self.open()['action_key'],'임무 납품')
        before=self.rows();token=self.select('임무 납품')
        self.assertEqual(self.rows(),before)
        self.world.packet(0x242,intent_request(token))
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.world.native['state'],'CLOSING')
        self.assertEqual(self.world.native['intent']['state'],'FAILED')
        self.world.packet(0x242,intent_request(token))
        self.assertEqual(self.rows(),before)
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertEqual(self.open()['action_key'],'임무 납품')
        self.assertEqual(self.rows(),before)

    def test_home_closes_before_position_and_cancels_intent(self):
        self.open();token=self.select('임무 수락');before=self.rows()
        self.sent.clear();self.world.command('!home')
        self.assertIsNone(self.world.native)
        self.assertIn(struct.pack('<IB',self.instructor,0x2b),self.sent[0])
        self.assertIn(struct.pack('<IB',self.world.player_id,7),self.sent[1])
        self.world.packet(0x242,intent_request(token))
        self.assertIsNone(self.store.quest_status(self.world.character['id'])[0])
        self.assertNotEqual(self.rows(),before)

    def test_travel_closes_before_map_and_old_intent_is_dead(self):
        self.open();token=self.select('임무 수락')
        self.sent.clear();self.world.command('!travel K08')
        self.assertIsNone(self.world.native)
        self.assertIsNotNone(self.world.pending)
        self.assertIn(struct.pack('<IB',self.instructor,0x2b),self.sent[0])
        self.assertEqual(struct.unpack_from('<I',self.sent[1],5)[0],0x21f)
        self.world.packet(0x242,intent_request(token))
        self.world.packet(0x383,struct.pack('<I',0x383))
        self.assertIsNone(self.store.quest_status(self.world.character['id'])[0])


class NativeMenuTcpTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'native-tcp.sqlite3'
        self.store=CharacterStore(self.path)
        character=self.store.create(0,'NativeTcp',APPEARANCE)
        self.character=self.store.claim_grant(character['id'])
        self.instructor=next(row['wire_id'] for row in self.store.ensure_npcs(
            self.character['id'],'K07') if row['npc_key']=='K07/instructor')
        self.messages=[]

    def start(self,fail_opcode=None,fail_mode=None,native_dialogue=True):
        server=create_server(port=0,logger=self.messages.append,save_path=self.path,
                             native_dialogue=native_dialogue)
        if fail_opcode is not None:
            class FailingHandler(Handler):
                def game_packet(self,payload):
                    if (self.world is not None and
                            struct.unpack_from('<I',payload)[0]==fail_opcode):
                        original=self.world.send
                        def fail(wire):
                            if fail_mode=='partial': self.request.sendall(wire[:7])
                            elif fail_mode=='post': original(wire)
                            raise OSError('injected native menu response failure')
                        self.world.send=fail
                    return super().game_packet(payload)
            server.RequestHandlerClass=FailingHandler
        return server

    def enter(self,server,slot=0):
        sock=socket.create_connection(server.server_address,timeout=3)
        receive_wire(sock)  # D assignment.
        sock.sendall(LOGIN_WIRE);receive_wire(sock)
        sock.sendall(frame(b'#',struct.pack('<IB',0x21b,slot)))
        entry=receive_wire(sock);receive_wire(sock)
        sock.sendall(frame(b'#',READY))
        return sock,entry

    @staticmethod
    def stop(server,sock):
        if sock is not None: sock.close()
        server.shutdown();server.server_close()

    def open_accept(self,sock,npc_id=None):
        npc_id=self.instructor if npc_id is None else npc_id
        sock.sendall(frame(b'#',target_action(2,npc_id)))
        opening=receive_wire(sock)
        self.assertIn(struct.pack('<IB',npc_id,0x2a),opening)
        self.assertIn('임무 수락'.encode('cp949'),opening)
        sock.sendall(frame(b'#',body_request('#init')))
        release=receive_wire(sock)
        self.assertIn(struct.pack('<IB',npc_id,0x61),release)
        sock.sendall(frame(b'#',body_request('임무 수락')))
        body=receive_wire(sock)
        return token_from_body(body)

    @staticmethod
    def drain_eof(sock):
        chunks=[]
        while True:
            part=sock.recv(65536)
            if not part: return b''.join(chunks)
            chunks.append(part)

    def test_loopback_selection_commits_once_and_relogin_restores(self):
        server=self.start();sock=None
        try:
            sock,_=self.enter(server)
            revision=self.store.get(0)['revision']
            token=self.open_accept(sock)
            self.assertIsNone(self.store.quest_status(self.character['id'])[0])
            wire=frame(b'#',intent_request(token))
            sock.sendall(wire[:7]);sock.sendall(wire[7:]+wire+frame(b'#',struct.pack('<I',0x383)))
            result=receive_wire(sock)
            self.assertIn(struct.pack('<IB',self.instructor,0x61),result)
            self.assertEqual(self.store.quest_status(self.character['id'])[0]['state'],'active')
            self.assertEqual(self.store.get(0)['revision'],revision+1)
        finally:
            self.stop(server,sock)
        server=self.start();sock=None
        try:
            sock,entry=self.enter(server)
            saved=self.store.get(0)
            self.assertIn(serialize_player(saved),entry)
            self.assertEqual(self.store.quest_status(saved['id'])[0]['state'],'active')
            # The old connection's pair cannot act on a new connection.
            sock.sendall(frame(b'#',intent_request(token)))
            self.assertEqual(self.store.quest_status(saved['id'])[0]['state'],'active')
        finally:
            self.stop(server,sock)

    def test_other_connection_token_does_not_consume_current_menu(self):
        second=self.store.create(1,'NativeOther',APPEARANCE)
        second=self.store.claim_grant(second['id'])
        other_npc=next(row['wire_id'] for row in self.store.ensure_npcs(
            second['id'],'K07') if row['npc_key']=='K07/instructor')
        server=self.start();first=other=None
        try:
            first,_=self.enter(server,0);other,_=self.enter(server,1)
            first_token=self.open_accept(first)
            other_token=self.open_accept(other,other_npc)
            first.sendall(frame(b'#',intent_request(other_token)))
            other.sendall(frame(b'#',intent_request(first_token)))
            for sock,npc_id in ((first,self.instructor),(other,other_npc)):
                sock.sendall(frame(b'#',body_request('#init')))
                self.assertIn(struct.pack('<IB',npc_id,0x61),receive_wire(sock))
            self.assertIsNone(self.store.quest_status(self.character['id'])[0])
            self.assertIsNone(self.store.quest_status(second['id'])[0])
            for sock,token in ((first,first_token),(other,other_token)):
                sock.sendall(frame(b'#',intent_request(token)))
                receive_wire(sock)
            self.assertEqual(self.store.quest_status(self.character['id'])[0]['state'],'active')
            self.assertEqual(self.store.quest_status(second['id'])[0]['state'],'active')
        finally:
            if first is not None: first.close()
            self.stop(server,other)

    def test_body_and_committed_result_send_failures_recover(self):
        for opcode,mode in ((0x226,'first'),(0x226,'partial'),(0x226,'post'),
                            (0x242,'first'),(0x242,'partial'),(0x242,'post')):
            with self.subTest(opcode=hex(opcode),mode=mode),tempfile.TemporaryDirectory() as folder:
                self.path=Path(folder)/'failure.sqlite3'
                self.store=CharacterStore(self.path)
                c=self.store.create(0,'FailNative',APPEARANCE)
                self.character=self.store.claim_grant(c['id'])
                self.instructor=next(row['wire_id'] for row in self.store.ensure_npcs(
                    c['id'],'K07') if row['npc_key']=='K07/instructor')
                server=self.start(fail_opcode=opcode,fail_mode=mode);sock=None
                try:
                    sock,_=self.enter(server)
                    sock.sendall(frame(b'#',target_action(2,self.instructor)))
                    receive_wire(sock)
                    sock.sendall(frame(b'#',body_request('임무 수락')))
                    if opcode==0x242:
                        token=token_from_body(receive_wire(sock))
                        sock.sendall(frame(b'#',intent_request(token)))
                    self.drain_eof(sock)
                finally:
                    self.stop(server,sock)
                quest=self.store.quest_status(self.character['id'])[0]
                self.assertEqual(quest is not None,opcode==0x242)
                self.assertTrue(any('character_flushed' in line for line in self.messages))
                server=self.start();sock=None
                try:
                    sock,entry=self.enter(server)
                    self.assertIn(serialize_player(self.store.get(0)),entry)
                    self.assertEqual(self.store.quest_status(self.character['id'])[0] is not None,
                                     opcode==0x242)
                finally:
                    self.stop(server,sock)

    def test_sql_rollback_and_native_off_default(self):
        server=self.start(native_dialogue=False);sock=None
        try:
            self.assertFalse(server.native_dialogue)
            sock,_=self.enter(server)
            sock.sendall(frame(b'#',target_action(2,self.instructor)))
            reply=receive_wire(sock)
            self.assertNotIn(struct.pack('<IB',self.instructor,0x2a),reply)
        finally:
            self.stop(server,sock)
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_native_accept BEFORE INSERT ON quest_progress BEGIN SELECT RAISE(ABORT,'quest'); END")
        server=self.start();sock=None
        try:
            sock,_=self.enter(server)
            token=self.open_accept(sock)
            sock.sendall(frame(b'#',intent_request(token)))
            self.drain_eof(sock)
        finally:
            self.stop(server,sock)
            with self.store.connect() as db: db.execute('DROP TRIGGER abort_native_accept')
        self.assertIsNone(self.store.quest_status(self.character['id'])[0])


if __name__=='__main__': unittest.main(verbosity=2)
