"""Potion 191 and whole-stack inventory paths with temporary saves only."""
import copy
import socket
from pathlib import Path
import struct
import tempfile
import unittest

from arcane.character_store import CharacterStore, SaveError
from arcane.local_world import LocalWorld
from test_local_world import APPEARANCE
from test_local_login import LOGIN_WIRE, receive_wire
from arcane.local_probe import create_server
from arcane.arcane_protocol import frame
from test_map_item import use_map
from arcane.world_protocol import map_inventory


class InventoryWorldTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store=CharacterStore(Path(self.temp.name)/'world.sqlite3')
        c=self.store.create(0,'PotionUser',APPEARANCE)
        c=self.store.claim_grant(c['id']); c['hp']=1; self.store.save(c)
        self.sent=[]; self.logs=[]
        self.world=LocalWorld(c,self.store,self.sent.append,self.logs.append)
        self.world.enter(); self.world.packet(0x370,struct.pack('<IH',0x370,0xffff))
        self.sent.clear()
        self.item=next(item for item in c['items'] if item['definition_id']==191)

    def pick(self):
        item=self.item; c=self.world.character
        return struct.pack('<IBIIIII',0x23e,0,item['wire_id'],item['wire_id'],191,
                           item['quantity'],c['object_id'])

    def place(self,destination,slot=0,source=1):
        return struct.pack('<IBIIBBBB',0x232,0,self.item['wire_id'],0x7fffffff,
                           0,destination,slot,source)

    def test_potion_drag_bag_quick_bag_and_relogin(self):
        c=self.world.character
        self.world.packet(0x23e,self.pick())
        self.world.packet(0x232,self.place(2,20))
        saved=self.store.get(0)
        potion=next(item for item in saved['items'] if item['definition_id']==191)
        self.assertEqual((potion['container'],potion['slot'],potion['quantity']),(2,20,5))
        self.assertIn(struct.pack('<IHH',potion['wire_id'],191,5),map_inventory(saved,2))
        self.item=potion
        self.world.packet(0x23e,self.pick())
        self.world.packet(0x232,self.place(0,0,2))
        restored=CharacterStore(self.store.path).get(0)
        potion=next(item for item in restored['items'] if item['definition_id']==191)
        self.assertEqual((potion['container'],potion['slot']),(0,1))

    def test_potion_use_count_hp_and_final_native_remove_event(self):
        c=self.world.character; oid=self.item['wire_id']
        for remaining in (4,3,2,1,0):
            self.world.packet(0x231,use_map(oid))
            saved=self.store.get(0)
            self.assertEqual(saved['hp'],65)
            if remaining:self.assertIn(b'\x39'+struct.pack('<II',oid,remaining),self.sent[-1])
            else:self.assertNotIn(b'\x39'+struct.pack('<II',oid,0),self.sent[-1])
            self.assertIn(b'\x20',self.sent[-1])
            cancel=self.sent[-1].index(b'\x20'+struct.pack('<II',0x7fffffff,0x7fffffff))
            if remaining:
                self.assertLess(cancel,self.sent[-1].index(b'\x39'+struct.pack('<II',oid,remaining)))
                self.assertFalse(b'\x22'+struct.pack('<I',oid) in self.sent[-1])
                c['hp']=1; self.store.save(c)
            else:
                self.assertLess(cancel,self.sent[-1].index(b'\x22'+struct.pack('<I',oid)))
                self.assertIn(b'\x22'+struct.pack('<I',oid),self.sent[-1])
        self.assertFalse(any(item['wire_id']==oid for item in self.store.get(0)['items']))
        self.assertEqual(sum(1 for item in self.store.claim_grant(c['id'])['items'] if item['definition_id']==191),0)

    def test_full_hp_and_held_potion_do_not_consume(self):
        c=self.world.character; oid=self.item['wire_id']
        c['hp']=72; self.store.save(c)
        before=self.store.get(0)
        with self.assertRaises(SaveError):self.world.packet(0x231,use_map(oid))
        self.assertEqual(self.store.get(0),before)
        c['hp']=1; self.store.save(c)
        self.world.packet(0x23e,self.pick()); self.sent.clear()
        before=self.store.get(0)
        self.world.packet(0x231,use_map(oid))
        self.assertEqual(self.store.get(0),before)
        self.assertIsNone(self.world.held_item)
        self.assertIn(b'\x39'+struct.pack('<II',oid,5),self.sent[0])
        self.assertIn(b'\x20'+struct.pack('<II',0x7fffffff,0x7fffffff),self.sent[0])

    def test_sql_abort_and_send_failure_preserve_atomic_commits(self):
        c=self.world.character; oid=self.item['wire_id']
        before=copy.deepcopy(self.store.get(0))
        original=self.store.consume_potion
        self.store.consume_potion=lambda *_args: (_ for _ in ()).throw(OSError('injected'))
        try:
            with self.assertRaises(OSError):self.world.packet(0x231,use_map(oid))
        finally:self.store.consume_potion=original
        self.assertEqual(self.store.get(0),before)
        self.world.send=lambda _wire: (_ for _ in ()).throw(ConnectionError('injected'))
        with self.assertRaises(ConnectionError):self.world.packet(0x231,use_map(oid))
        restored=CharacterStore(self.store.path).get(0)
        potion=next(item for item in restored['items'] if item['wire_id']==oid)
        self.assertEqual((restored['hp'],potion['quantity']),(65,4))


class InventorySessionTests(unittest.TestCase):
    def test_tcp_potion_use_restarts_with_committed_hp_and_count(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'session.sqlite3'; logs=[]; sockets=[]
            server=create_server(port=0,logger=logs.append,save_path=path)
            try:
                c=server.store.create(0,'PotionTCP',APPEARANCE)
                c['hp']=1; server.store.save(c)
                def enter(current_server):
                    sock=socket.create_connection(current_server.server_address,timeout=3)
                    sockets.append(sock); receive_wire(sock)
                    sock.sendall(LOGIN_WIRE); receive_wire(sock)
                    sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                    entry=receive_wire(sock); receive_wire(sock)
                    sock.sendall(frame(b'#',struct.pack('<IH',0x370,0xffff)))
                    return sock,entry
                sock,entry=enter(server)
                potion=next(item for item in server.store.get(0)['items'] if item['definition_id']==191)
                self.assertIn(struct.pack('<IHH',potion['wire_id'],191,5),entry)
                sock.sendall(frame(b'#',use_map(potion['wire_id'])))
                answer=receive_wire(sock)
                self.assertIn(b'\x39'+struct.pack('<II',potion['wire_id'],4),answer)
                saved=server.store.get(0)
                self.assertEqual(saved['hp'],65)
                for old in sockets: old.close()
                sockets=[]; server.shutdown(); server.server_close()
                server=create_server(port=0,logger=logs.append,save_path=path)
                _,entry=enter(server)
                self.assertIn(struct.pack('<IHH',potion['wire_id'],191,4),entry)
                self.assertEqual(server.store.get(0)['hp'],65)
            finally:
                for sock in sockets:sock.close()
                server.shutdown(); server.server_close()


if __name__=='__main__':unittest.main(verbosity=2)
