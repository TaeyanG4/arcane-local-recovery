"""Manual corpses: durable ownership, native wire and reconnect boundaries."""
import copy
import sqlite3
import struct
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from arcane.character_store import CharacterStore, SaveError
from arcane.local_world import LocalWorld
from test_local_world import APPEARANCE
from arcane.world_protocol import (batch, combat_hit, combat_death, creature_attack,
                            event, serialize_player, spawn, UNASSIGNED_ID)

ROOT=Path(__file__).resolve().parents[1]
READY=struct.pack('<IH',0x370,0xffff)


class CorpseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'corpse.sqlite3'
        self.store=CharacterStore(self.path)
        c=self.store.create(0,'Loot',APPEARANCE)
        self.sent=[];self.now=0
        self.world=LocalWorld(c,self.store,self.sent.append,lambda _:None,
                              lambda:self.now,wall_clock=lambda:1000+self.now)
        self.world.enter();self.world.packet(0x370,READY);self.sent.clear()

    def kill(self,definition=205):
        target=next(row for row in self.world.targets.values() if row['definition_id']==definition)
        with self.store.connect() as db:db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target['wire_id'],))
        self.world.install_encounters(self.store.load_encounters(self.world.character['id'],'K07'))
        self.world.attack(target['wire_id'])
        return self.store.inspect_corpse(self.world.character['id'],self.world.character['revision'],
                                         target['wire_id'],self.world.epoch_ms())

    def pick(self,corpse):
        self.world.packet(0x32c,struct.pack('<II',0x32c,corpse['wire_id']))
        identity=corpse['loot_wire_id']
        self.world.packet(0x23e,struct.pack('<IBIIIII',0x23e,0,identity,identity,135,0,corpse['wire_id']))

    def place(self,corpse,destination=0,slot=0):
        self.world.packet(0x232,struct.pack('<IBIIBBBB',0x232,0,corpse['loot_wire_id'],
                                          UNASSIGNED_ID,0,destination,slot,1))

    def test_corpse_survives_respawn_and_reconnect_without_auto_loot(self):
        corpse=self.kill();self.now=600
        self.world.tick()
        self.assertIn(corpse['wire_id'],self.world.corpses)
        self.assertNotIn(corpse['wire_id'],self.world.targets)
        ids={row['wire_id'] for row in self.world.targets.values()}
        self.assertNotIn(corpse['loot_wire_id'],ids)
        self.assertEqual(self.world.drain_pending_loot(),0)
        rejoined=LocalWorld(self.store.get(0),self.store,self.sent.append,lambda _:None,
                            lambda:self.now,wall_clock=lambda:1600)
        rejoined.enter()
        self.assertIn(corpse['wire_id'],rejoined.corpses)
        dead=rejoined.target_snapshot(corpse)
        self.assertIn(spawn(dead),self.sent[-2])
        self.assertFalse(any(i['definition_id']==135 for i in rejoined.character['items']))
        self.assertEqual(self.store.get(0)['kills'],1)

    def test_manual_bag_and_quick_transfer_keep_wire_id_and_no_duplicate_award(self):
        for destination,slot in ((0,0),(2,20)):
            corpse=self.kill();self.pick(corpse)
            before=copy.deepcopy(self.store.get(0))
            self.assertEqual(self.world.held_item['wire_id'],corpse['loot_wire_id'])
            self.place(corpse,destination,slot)
            saved=self.store.get(0)
            item=next(i for i in saved['items'] if i['wire_id']==corpse['loot_wire_id'])
            self.assertEqual((item['container'],item['quantity']),(destination,1))
            self.assertEqual(saved['kills'],before['kills'])
            self.assertEqual(saved['experience'],before['experience'])
            self.assertIsNone(self.world.held_item)
            with self.assertRaises(SaveError):
                self.store.take_corpse_item(saved['id'],saved['revision'],corpse['wire_id'],
                    corpse['loot_wire_id'],destination,slot,self.world.epoch_ms())
            self.assertEqual(self.store.get(0),saved)
            self.now+=1

    def test_cancel_reopen_and_same_map_jump_leave_item_in_corpse(self):
        corpse=self.kill();self.pick(corpse);self.world.cancel_map_drag()
        self.assertIsNone(self.world.held_item)
        self.pick(corpse)
        self.world.command('jump e 50')
        self.assertIsNone(self.world.held_item)
        self.world.packet(0x370,READY)
        self.assertIsNone(self.world.open_corpse_id)
        self.assertIn(corpse['wire_id'],self.world.corpses)
        self.pick(corpse);self.place(corpse)
        self.assertIn(corpse['loot_wire_id'],[i['wire_id'] for i in self.store.get(0)['items']])

    def test_sql_failure_restores_cursor_and_keeps_loot_then_retry_succeeds(self):
        corpse=self.kill();self.pick(corpse);before=self.store.get(0)
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_loot BEFORE INSERT ON items WHEN NEW.definition_id=135 BEGIN SELECT RAISE(ABORT,'test'); END")
        self.place(corpse)
        self.assertEqual(self.store.get(0),before)
        self.assertIsNone(self.world.held_item)
        self.assertEqual(self.store.inspect_corpse(before['id'],before['revision'],
                          corpse['wire_id'],self.world.epoch_ms())['loot_state'],'pending')
        with self.store.connect() as db:db.execute('DROP TRIGGER reject_loot')
        self.pick(corpse);self.place(corpse)
        self.assertEqual(sum(i['definition_id']==135 for i in self.store.get(0)['items']),1)

    def test_send_failure_after_transfer_is_recovered_without_duplicate(self):
        corpse=self.kill();self.pick(corpse)
        self.world.send=lambda _:(_ for _ in ()).throw(ConnectionError('send'))
        with self.assertRaises(ConnectionError):self.place(corpse)
        saved=self.store.get(0)
        self.assertIsNone(self.world.held_item)
        item=next(i for i in saved['items'] if i['wire_id']==corpse['loot_wire_id'])
        self.assertEqual(item['quantity'],1)
        self.assertEqual(CharacterStore(self.path).get(0),saved)
        self.assertEqual(self.store.materialize_pending_loot(saved['id'],saved['revision'])[1],[])

    def test_foreign_far_wrong_map_and_stale_revision_cannot_take_loot(self):
        corpse=self.kill();c=self.world.character
        other=self.store.create(1,'Other',APPEARANCE)
        with self.assertRaises(SaveError):
            self.store.take_corpse_item(other['id'],other['revision'],corpse['wire_id'],
                                       corpse['loot_wire_id'],0,0,self.world.epoch_ms())
        original=copy.deepcopy(c)
        for changes in (dict(x=1,y=1),dict(map='K08'),dict(z=64)):
            self.world.commit(dict(self.world.character,**changes))
            changed=self.world.character
            with self.assertRaises(SaveError):
                self.store.take_corpse_item(changed['id'],changed['revision'],corpse['wire_id'],
                                           corpse['loot_wire_id'],0,0,self.world.epoch_ms())
            self.world.commit(dict(self.world.character,**{k:original[k] for k in ('map','x','y','z')}))
        with self.assertRaises(SaveError):
            self.store.take_corpse_item(c['id'],original['revision'],corpse['wire_id'],
                                       corpse['loot_wire_id'],0,0,self.world.epoch_ms())
        self.assertFalse(any(i['definition_id']==135 for i in self.store.get(0)['items']))

    def test_pick_requires_open_owner_and_rechecks_distance_at_place(self):
        corpse=self.kill();identity=corpse['loot_wire_id']
        self.world.packet(0x23e,struct.pack('<IBIIIII',0x23e,0,identity,identity,135,0,corpse['wire_id']))
        self.assertIsNone(self.world.held_item)
        self.pick(corpse)
        self.world.commit(dict(self.world.character,x=1,y=1))
        self.place(corpse)
        self.assertIsNone(self.world.held_item)
        self.assertFalse(any(i['definition_id']==135 for i in self.store.get(0)['items']))

    def test_full_bag_and_occupied_quick_slot_preserve_corpse(self):
        corpse=self.kill();c=self.world.character
        with self.store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,?,135,1,0,?)',
                           (110000000+slot,c['id'],slot))
            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,?,135,1,2,20)',
                       (110000100,c['id']))
        self.world.publish(self.store.get(0))
        for container,slot in ((0,0),(2,20)):
            self.pick(corpse);before=self.store.get(0);self.place(corpse,container,slot)
            self.assertEqual(self.store.get(0),before)
            self.assertIsNone(self.world.held_item)

    def test_empty_corpses_expire_but_open_panel_and_unclaimed_items_are_retained(self):
        corpse=self.kill(209);self.world.corpse_stock_request(corpse['wire_id'])
        self.now=31;self.world.tick()
        self.assertIn(corpse['wire_id'],self.world.corpses) # UI still refers to it.
        self.world.open_corpse_id=None;self.world.tick()
        self.assertNotIn(corpse['wire_id'],self.world.corpses)
        corpse=self.kill();self.pick(corpse);self.place(corpse)
        self.now+=31;self.world.tick()
        self.assertIn(corpse['wire_id'],self.world.corpses)
        self.world.command('travel a16');self.world.packet(0x370,READY)
        self.world.command('home');self.world.packet(0x370,READY)
        self.assertNotIn(corpse['wire_id'],self.world.corpses)

    def test_counter_attack_is_delayed_remote_only_and_cancelled_by_map_reload(self):
        target=self.world.target
        self.world.attack(target['wire_id'])
        self.assertIn(struct.pack('<IB',target['wire_id'],0x0b),self.sent[0])
        self.assertIn(struct.pack('<IB',self.world.player_id,0x0b),self.sent[0])
        self.assertNotIn(struct.pack('<IB',target['wire_id'],0x14),self.sent[0])
        self.now=.4;self.world.tick()
        expected=batch(self.world.player_id,[creature_attack(target,self.world.player_id)])
        self.assertIn(expected,self.sent)
        self.now=1;self.world.attack(target['wire_id'])
        self.world.command('jump e 10');self.world.packet(0x370,READY)
        self.sent.clear();self.now=1.5;self.world.tick()
        self.assertNotIn(expected,self.sent)


class CorpseMigrationTests(unittest.TestCase):
    def test_v6_backup_and_atomic_failure_preserve_legacy_claims(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'old.sqlite3';store=CharacterStore(path)
            c=store.create(0,'Legacy',APPEARANCE)
            target=store.ensure_encounters(c['id'],'K07')[0]
            with store.connect() as db:
                db.execute('DROP TABLE corpses')
                db.execute('PRAGMA user_version=6')
                db.execute('''INSERT INTO kill_claims VALUES(?,?,?,?,?,10,135,1,'pending',NULL)''',
                           (c['id'],target['spawn_key'],1,target['wire_id'],1000))
                db.execute('CREATE VIEW corpses AS SELECT 1 AS occupied')
            with self.assertRaises(SaveError):CharacterStore(path)
            with store.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],6)
                self.assertEqual(db.execute('SELECT loot_state FROM kill_claims').fetchone()[0],'pending')
                db.execute('DROP VIEW corpses')
            reopened=CharacterStore(path)
            self.assertEqual(reopened.get(0),c)
            with reopened.connect() as db:self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],7)
            for backup in (Path(folder)/'backups').glob('*.sqlite3'):
                with closing(sqlite3.connect(backup)) as db:
                    self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],6)
                    self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            saved,items=reopened.materialize_pending_loot(c['id'],c['revision'])
            self.assertEqual(len(items),1)
            self.assertEqual(reopened.materialize_pending_loot(c['id'],saved['revision'])[1],[])


class CorpseNativeTests(unittest.TestCase):
    def test_original_motion_and_container_transfer_accept_server_wire(self):
        sys.path[:0]=[str(ROOT/'inspection/combat-research'),str(ROOT/'inspection/shop-protocol-research')]
        import probe_native_combat as combat
        import shop_refresh_probe as bag
        from native_codec import NativeCodec
        from arcane.shop_protocol import stock_body
        from test_native_protocol import NativeProtocolTests
        for creature in (205,209):
            with self.subTest(creature=creature):
                combat.probe(creature);combat.probe_attack(creature)
                c,player,animal,owner,target=combat.prepared(creature)
                self.assertEqual(combat_hit(animal,player['object_id'],33,7),combat.hit_wire(animal,player['object_id'],33,7))
                c.dispatch(player['object_id'],[combat_hit(animal,player['object_id'],33,7),combat_death(animal,player['object_id'])])
                self.assertEqual(c.uc.mem_read(target+0x66,2),b'\0\0')
                writer=NativeProtocolTests();writer.codec=NativeCodec()
                raw=writer.native_action(1,args=[(5,player['object_id'])])
                self.assertEqual(creature_attack(animal,player['object_id'])[5:],
                                 struct.pack('<HH',animal['x'],animal['y'])+raw[8:])
                corpse=dict(animal,hp=0)
                c.reading=True;c.actor=c.construct();c.read_into(serialize_player(corpse))
                self.assertEqual(c.uc.mem_read(c.actor+0x22,2),struct.pack('<H',170))
        self.assertEqual(stock_body(bag.OWNER,bag.STOCK_ID,1,135),
                         bag.stock_wire(bag.STOCK_ID,135,1,color=0))
        bag.case_corpse_transfer();bag.case_corpse_transfer(2,20)


if __name__=='__main__':unittest.main()
