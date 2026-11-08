"""Provisional named placement: offline migration and live role boundaries."""
import sqlite3
import struct
import tempfile
import unittest
from contextlib import contextmanager, closing
from pathlib import Path
from unittest import mock

from arcane.character_store import (CharacterStore, SaveError, SaveLease, NPC_CONFIG,
                             LEGACY_NPC_CONFIG, NPC_REVISIONS, ITEM_ID_LIMIT)
from arcane.local_probe import create_server
from arcane.local_world import LocalWorld
from test_local_world import APPEARANCE, target_action
from test_native_menu import READY, body_request
from arcane.world_protocol import serialize_player, spawn


def place_for_npc(store,owner_id,key):
    """Prepare a disposable character near a merchant; not a walking test."""
    config=next(row for row in NPC_CONFIG if row[0]==key)
    with store.connect() as db:
        db.execute('UPDATE characters SET x=?,y=?,z=? WHERE id=?',(*config[3:6],owner_id))
    return store.get_by_id(owner_id)


class NamedNpcMigrationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'named.sqlite3'
        self.store=CharacterStore(self.path)
        self.owner=self.store.create(0,'Named',APPEARANCE)['id']

    def legacy(self,owner):
        with self.store.connect() as db:
            for key,field,definition,x,y,z,name in LEGACY_NPC_CONFIG:
                wire=self.store._allocate_wire_id(db)
                db.execute('''INSERT INTO npc_instances
                    (owner_id,npc_key,map,definition_id,x,y,z,display_name,wire_id)
                    VALUES(?,?,?,?,?,?,?,?,?)''',(owner,key,field,definition,x,y,z,name,wire))

    def state(self,exclude=()):
        with self.store.connect() as db:
            names=[row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {name:tuple(tuple(row) for row in db.execute(f'SELECT * FROM "{name}" ORDER BY rowid'))
                    for name in names if name not in exclude}

    def test_all_owner_migration_preserves_ids_progress_and_backup(self):
        self.legacy(self.owner)
        other=self.store.create(1,'Other',APPEARANCE)['id'];self.legacy(other)
        unvisited=self.store.create(2,'Unvisited',APPEARANCE)['id']
        self.store.claim_grant(self.owner)
        with self.store.connect() as db:
            wire=db.execute("SELECT wire_id FROM npc_instances WHERE owner_id=? AND npc_key='K07/instructor'",(self.owner,)).fetchone()[0]
        self.store.accept_quest(self.owner,self.store.get(0)['revision'],wire)
        before=self.state(); protected=self.state(('npc_instances','item_allocator'))
        result=self.store.migrate_named_npcs()
        self.assertEqual(result['owners'],[self.owner,other])
        self.assertEqual(self.state(('npc_instances','item_allocator')),protected)
        with closing(sqlite3.connect(result['backup'])) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(tuple(db.execute('SELECT * FROM npc_instances ORDER BY rowid')),before['npc_instances'])
        for owner in (self.owner,other):
            current=self.store.ensure_npcs(owner,'K07')
            self.assertEqual(len(current),4)
            for old in before['npc_instances']:
                if old[0]==owner:
                    row=next(row for row in current if row['npc_key']==old[1])
                    self.assertEqual(row['wire_id'],old[-2])
            self.assertEqual(self.store._named_placement_version(current),2)
        done=self.state()
        self.assertEqual(self.store.migrate_named_npcs(),dict(owners=[],backup=None))
        self.assertEqual(self.state(),done)
        self.assertEqual(len(self.store.ensure_npcs(unvisited,'K07')),4)
        self.assertEqual(CharacterStore(self.path).ensure_npcs(self.owner,'K07'),self.store.ensure_npcs(self.owner,'K07'))

    def test_rejects_custom_partial_mixed_and_colliding_rows(self):
        self.store.claim_grant(self.owner)
        self.legacy(self.owner)
        cases=("UPDATE npc_instances SET x=x+1 WHERE npc_key='K07/food'",
               "DELETE FROM npc_instances WHERE npc_key='K07/food'",
               "UPDATE npc_instances SET config_revision=2 WHERE npc_key='K07/food'",
               "UPDATE npc_instances SET map='L12' WHERE npc_key='K07/pharmacist'",
               "UPDATE npc_instances SET wire_id=(SELECT wire_id FROM items WHERE wire_id>=100000000 LIMIT 1) WHERE npc_key='K07/food'",
               f"UPDATE item_allocator SET next_item_id={ITEM_ID_LIMIT+1}")
        baseline=self.path.read_bytes()
        for sql in cases:
            with self.subTest(sql=sql):
                self.path.write_bytes(baseline)
                with self.store.connect() as db: db.execute(sql)
                before=self.state()
                with self.assertRaises(SaveError): self.store.migrate_named_npcs()
                self.assertEqual(self.state(),before)
                self.assertFalse((self.path.parent/'backups').exists())

    def test_update_insert_and_allocator_failures_roll_back_all_owners(self):
        self.legacy(self.owner)
        other=self.store.create(1,'Second',APPEARANCE)['id'];self.legacy(other)
        for condition in ("BEFORE UPDATE ON npc_instances WHEN NEW.owner_id=2",
                          "BEFORE INSERT ON npc_instances WHEN NEW.owner_id=2",
                          "BEFORE UPDATE ON item_allocator WHEN NEW.next_item_id>OLD.next_item_id"):
            with self.subTest(condition=condition):
                with self.store.connect() as db:
                    db.execute(f"CREATE TRIGGER stop_migration {condition} BEGIN SELECT RAISE(ABORT,'injected'); END")
                before=self.state()
                with self.assertRaises(sqlite3.IntegrityError): self.store.migrate_named_npcs()
                self.assertEqual(self.state(),before)
                with self.store.connect() as db: db.execute('DROP TRIGGER stop_migration')
        with self.store.connect() as db:
            db.execute('UPDATE item_allocator SET next_item_id=?',(ITEM_ID_LIMIT,))
        before=self.state()
        with self.assertRaises(SaveError): self.store.migrate_named_npcs()
        self.assertEqual(self.state(),before)

    def test_backup_failure_and_preflight_race_publish_nothing(self):
        self.legacy(self.owner);before=self.state()
        with mock.patch.object(self.store,'backup',side_effect=OSError('backup unavailable')):
            with self.assertRaises(OSError): self.store.migrate_named_npcs()
        self.assertEqual(self.state(),before)
        actual=self.store.backup
        def changed_backup():
            path=actual()
            with self.store.connect() as db:
                db.execute("UPDATE npc_instances SET x=x+1 WHERE npc_key='K07/food'")
            return path
        with mock.patch.object(self.store,'backup',side_effect=changed_backup):
            with self.assertRaises(SaveError):self.store.migrate_named_npcs()
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM npc_instances WHERE config_revision=2').fetchone()[0],0)

    def test_uncertain_commit_is_not_published_and_retry_keeps_ids(self):
        self.legacy(self.owner)
        connect=self.store.connect
        @contextmanager
        def uncertain():
            with connect() as db:
                yield db
                changed=db.execute("SELECT 1 FROM npc_instances WHERE npc_key='K07/general_store'").fetchone()
            if changed: raise sqlite3.OperationalError('uncertain commit after durable write')
        with mock.patch.object(self.store,'connect',uncertain):
            with self.assertRaises(sqlite3.OperationalError): self.store.migrate_named_npcs()
        done=self.state()
        self.assertEqual(self.store.migrate_named_npcs()['owners'],[])
        self.assertEqual(self.state(),done)

    def test_server_owns_save_before_migration_and_releases_after_close(self):
        self.legacy(self.owner)
        with SaveLease(self.path):
            before=self.state()
            with self.assertRaises(SaveError):create_server(port=0,logger=lambda _:None,save_path=self.path)
            self.assertEqual(self.state(),before)
        server=create_server(port=0,logger=lambda _:None,save_path=self.path)
        try:
            self.assertEqual(len(server.store.ensure_npcs(self.owner,'K07')),4)
            before=self.state()
            with self.assertRaises(SaveError):create_server(port=0,logger=lambda _:None,save_path=self.path)
            with self.assertRaises(SaveError):self.store.migrate_named_npcs()
            self.assertEqual(self.state(),before)
        finally:server.shutdown();server.server_close()
        with SaveLease(self.path): pass

    def test_james_guidance_remote_and_config_changed_rejection(self):
        c=place_for_npc(self.store,self.owner,'K07/general_store')
        sent=[]
        world=LocalWorld(c,self.store,sent.append,lambda _:None,native_dialogue=True,native_shop=True)
        world.enter();world.packet(0x370,READY)
        james=next(row for row in world.npc_rows if row['npc_key']=='K07/general_store')
        before=self.state()
        world.packet(0x231,target_action(2,james['wire_id']))
        self.assertEqual(world.native['action_key'],'잡화상 안내')
        world.packet(0x226,body_request('잡화상 안내'))
        self.assertNotIn(b'DoBuy',sent[-1]);self.assertNotIn(b'SetEvent',sent[-1])
        self.assertEqual(self.state(),before)
        world.native_close_ack(struct.pack('<I',0x383))
        world.command('!talk james');world.command('!sell 닭고기');world.command('!quest accept')
        self.assertEqual(self.state(),before)
        world.npcs[james['wire_id']]=dict(james,config_revision=3)
        world._expire_interaction();self.assertIsNone(world.interaction)
        self.assertFalse(world.open_native(james['wire_id']))
        world.commit(dict(world.character,x=4208,y=3696))
        for key in ('K07/pharmacist','K07/food'):
            row=next(row for row in world.npc_rows if row['npc_key']==key)
            self.assertFalse(world.open_native(row['wire_id']))
            with self.store.connect() as db, self.assertRaises(SaveError):
                self.store._check_npc(db,world.character,key,row['wire_id'])

    def test_full_native_read_attach_four_npcs_and_population_lifetime(self):
        from test_client_arrival import ArrivalCodec
        codec=ArrivalCodec()
        c=self.store.get(0)
        player=codec.construct();codec.read_into(serialize_player(c));codec.local_owner(c['object_id'])
        item_before=bytes(codec.uc.mem_read(player+0x40c4,16))
        rows=self.store.ensure_npcs(self.owner,'K07')
        pointers=[]
        for row in rows:
            actor=codec.construct()
            codec.read_into(serialize_player(LocalWorld.npc_snapshot(row)))
            self.assertEqual(codec.write_actor(),serialize_player(LocalWorld.npc_snapshot(row)))
            codec.call(0x4c2b00,0x58dd1c,[actor])
            self.assertEqual(codec.call(0x4cca00,0x58cd28,[row['wire_id']]),actor)
            self.assertEqual(struct.unpack('<iii',codec.uc.mem_read(actor+4,12)),(row['x'],row['y'],row['z']))
            self.assertEqual(struct.unpack('<H',codec.uc.mem_read(actor+0x20,2))[0],row['definition_id'])
            self.assertEqual(codec.uc.mem_read(actor+0x3d0d,1),b'\x01')
            pointers.append(actor)
        self.assertEqual(len(set(pointers)),4)
        self.assertEqual(bytes(codec.uc.mem_read(player+0x40c4,16)),item_before)
        self.assertEqual(codec.call(0x4cca00,0x58cd28,[c['object_id']]),player)
        sent=[]
        world=LocalWorld(c,self.store,sent.append,lambda _:None)
        world.enter()
        population=sent[0]
        for row in rows:self.assertEqual(population.count(spawn(LocalWorld.npc_snapshot(row))),1)
        world.packet(0x370,READY);count=len(sent)
        world.packet(0x370,READY)
        self.assertEqual(len(sent),count)
        world.command('!travel K08');world.packet(0x370,READY)
        self.assertEqual(world.npc_rows,[])
        world.command('!home');world.packet(0x370,READY)
        self.assertEqual(world.npc_rows,rows)

    def test_initial_population_send_failure_keeps_migrated_ids(self):
        self.legacy(self.owner);self.store.migrate_named_npcs()
        rows=self.store.ensure_npcs(self.owner,'K07')
        before=self.state()
        def fail(_): raise OSError('injected population send failure')
        world=LocalWorld(self.store.get(0),self.store,fail,lambda _:None)
        with self.assertRaises(OSError):world.enter()
        self.assertEqual(self.store.ensure_npcs(self.owner,'K07'),rows)
        self.assertEqual(self.state()['npc_instances'],before['npc_instances'])
        reconnect=LocalWorld(self.store.get(0),self.store,lambda _:None,lambda _:None)
        reconnect.enter();reconnect.packet(0x370,READY)
        self.assertEqual(reconnect.npc_rows,rows)


if __name__=='__main__':unittest.main()
