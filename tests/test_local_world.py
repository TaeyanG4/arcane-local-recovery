"""Persistence, real TCP sessions, and training rules. Never launch the game."""
import copy
from pathlib import Path
import socket
import sqlite3
import struct
import tempfile
import unittest

from arcane.arcane_protocol import ProtocolError, cstring, frame
from arcane.character_store import CharacterStore, SaveError
from arcane.local_probe import create_server
from arcane.local_world import LocalWorld, TRAINING_CREATURE
from test_local_login import LOGIN_WIRE, EMPTY_LIST_WIRE, receive_wire
from arcane.world_protocol import parse_action, parse_creation

APPEARANCE = [15, 16, 17, 18, 0, 9, 3, 4, 0, 0, 0, 5, 7]


def creation(slot=0, name='아케인', appearance=APPEARANCE):
    return struct.pack('<IBB', 0x21a, 0, slot) + b'\0'*5 + cstring(name) + bytes(appearance)


def move_action(x=4208, y=3696, path=()):
    return (struct.pack('<IHH', 0x231, x, y) + b'\0\x19\x09O\x19'
            + bytes([len(path), 0x19]) + b''.join(struct.pack('<HH', *p) for p in path))


def target_action(kind, target_id, x=4208, y=3696):
    return (struct.pack('<IHH',0x231,x,y)+b'\0\x19'+bytes([kind])+b'O\x01\x05Y'
            +struct.pack('<I',target_id)+b'\x19\0\x19')


def action_with_ids(kind, ids=(), x=4208, y=3696):
    return (struct.pack('<IHH',0x231,x,y)+b'\0\x19'+bytes([kind])+b'O'
            +bytes([len(ids)])+b''.join(b'\x05Y'+struct.pack('<I',item) for item in ids)
            +b'\x19\0\x19')


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'save.sqlite3'
        self.store = CharacterStore(self.path)

    def test_save_reopen_idempotent_creation_and_backup(self):
        c = self.store.create(0, '아케인', APPEARANCE)
        c.update(x=4300, y=3800, hp=28, experience=70, kills=7, battle_mode=1)
        self.store.save(c)
        reopened = CharacterStore(self.path)
        saved = reopened.create(0, '아케인', APPEARANCE)
        for key in ('id','object_id','name','appearance','x','y','hp','experience','kills','battle_mode'):
            self.assertEqual(saved[key], c[key], key)
        backup = reopened.backup()
        self.assertEqual(CharacterStore(backup).get(0), saved)

    def test_conflicts_and_bad_creation_do_not_overwrite(self):
        original = self.store.create(0, 'Alpha', APPEARANCE)
        for slot, name, appearance in [(0,'Other',APPEARANCE),(1,'alpha',APPEARANCE),
                (5,'Bad',APPEARANCE),(1,'Bad Name',APPEARANCE),(1,'Bad😀',APPEARANCE),
                (1,'Zero',[0]+APPEARANCE[1:]),(1,'Sex',APPEARANCE[:4]+[2]+APPEARANCE[5:])]:
            with self.subTest(name=name), self.assertRaises(SaveError):
                self.store.create(slot,name,appearance)
        self.assertEqual(self.store.list(), [original])

    def test_future_schema_is_not_modified(self):
        with self.store.connect() as db:
            db.execute('PRAGMA user_version=999')
        with self.assertRaises(SaveError): CharacterStore(self.path)
        with self.store.connect() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],999)

    def test_v1_migration_backs_up_old_schema_and_preserves_progress(self):
        import sqlite3
        from contextlib import closing
        c=self.store.create(0,'OldSave',APPEARANCE)
        c.update(map='K08',x=4144,y=2992,experience=70,kills=7)
        self.store.save(c)
        with self.store.connect() as db:
            db.execute('DROP TABLE inventory_grants')
            db.execute('DROP TABLE item_allocator')
            db.execute('DROP TABLE items')
            db.execute('ALTER TABLE characters DROP COLUMN map_container')
            db.execute('ALTER TABLE characters DROP COLUMN map_slot')
            db.execute('ALTER TABLE characters DROP COLUMN revision')
            db.execute('PRAGMA user_version=1')
        reopened=CharacterStore(self.path)
        saved=reopened.get(0)
        for key in ('id','name','appearance','map','x','y','hp','experience','kills'):
            self.assertEqual(saved[key],c[key])
        self.assertEqual((saved['map_container'],saved['map_slot']),(0,0))
        backups=list((self.path.parent/'backups').glob('*.sqlite3'))
        self.assertEqual(len(backups),1)
        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertEqual(backup.execute('PRAGMA user_version').fetchone()[0],1)
            self.assertNotIn('map_slot',[row[1] for row in backup.execute('PRAGMA table_info(characters)')])
            self.assertEqual(backup.execute('SELECT map,experience,kills FROM characters').fetchone(),('K08',70,7))
        CharacterStore(self.path)
        self.assertEqual(len(list((self.path.parent/'backups').glob('*.sqlite3'))),1)


class WorldTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = CharacterStore(Path(self.temp.name)/'world.sqlite3')
        self.character = self.store.create(0,'Test',APPEARANCE)
        self.sent=[]; self.logs=[]; self.now=0
        self.world = LocalWorld(self.character,self.store,self.sent.append,self.logs.append,
                                lambda:self.now,wall_clock=lambda:1000+self.now)
        self.world.enter(); self.world.packet(0x370,struct.pack('<IH',0x370,0xffff))

    def test_movement_is_not_replayed_on_owner_and_completed_position_persists(self):
        self.sent.clear()
        payload=move_action(path=[(4224,3696),(4240,3712)])
        self.assertTrue(self.world.packet(0x231,payload))
        self.assertEqual(self.sent,[])  # No path reset on the already-moving owner.
        self.assertEqual((self.store.get(0)['x'],self.store.get(0)['y']),(4208,3696))
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4240,3712,8))
        self.assertEqual([self.store.get(0)[k] for k in ('x','y','z')],[4240,3712,8])
        self.world.packet(0x21c,struct.pack('<IBHHHB',0x21c,0,4250,3720,8,1))
        self.assertEqual(self.store.get(0)['battle_mode'],1)
        self.assertEqual(self.sent,[])  # A position report is not a teleport either.

    def test_duplicate_arrival_keeps_revision_and_resources(self):
        packet=struct.pack('<Iiii',0x239,4240,3712,0)
        before=self.store.get(0)
        self.world.packet(0x239,packet)
        committed=self.store.get(0)
        self.assertEqual(committed['revision'],before['revision']+1)
        sent=list(self.sent); edge=self.world.last_edge
        self.world.packet(0x239,packet)
        self.assertEqual(self.store.get(0),committed)
        self.assertEqual(self.world.character,committed)
        self.assertEqual(self.sent,sent)
        self.assertEqual(self.world.last_edge,edge)

    def test_arrival_rejects_bad_length_bounds_and_z_before_noop(self):
        valid=struct.pack('<Iiii',0x239,4208,3696,0)
        invalid=[valid[:-1],valid+b'X']+[struct.pack('<Iiii',0x239,x,y,z)
                 for x,y,z in ((-1,3696,0),(8160,3696,0),(4208,-1,0),
                               (4208,8160,0),(4208,3696,-1),(4208,3696,8193))]
        before=copy.deepcopy(self.world.character)
        for packet in invalid:
            with self.subTest(packet=packet.hex()),self.assertRaises(ProtocolError):
                self.world.packet(0x239,packet)
            self.assertEqual(self.world.character,before)
            self.assertEqual(self.store.get(0),before)

    def test_arrival_revision_race_does_not_publish_or_retry(self):
        before=copy.deepcopy(self.world.character)
        external=self.store.get(0)
        external['x']=4209
        self.store.save(external)
        with self.assertRaises(SaveError):
            self.world.packet(0x239,struct.pack('<Iiii',0x239,4276,3764,0))
        self.assertEqual(self.world.character,before)
        self.assertEqual((self.store.get(0)['x'],self.store.get(0)['revision']),
                         (4209,external['revision']))

    def test_separate_npc_selection_uses_arrived_position(self):
        # A synthetic near-edge NPC distinguishes origin from the final point.
        npc=next(row for row in self.world.npcs.values()
                 if row['npc_key']=='K07/instructor')
        npc['x'],npc['y']=4400,3764
        self.world.command('!talk 조교')
        self.assertIsNone(self.world.interaction)
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4276,3764,0))
        self.world.command('!talk 조교')
        self.assertEqual(self.world.interaction['wire_id'],npc['wire_id'])
        self.assertEqual((self.store.get(0)['x'],self.store.get(0)['y']),
                         (4276,3764))

    def test_c_combat_mode_and_p_player_attack_preference_are_distinct(self):
        self.sent.clear()
        before=self.store.get(0)
        self.world.packet(0x238,struct.pack('<IBB',0x238,0,1))
        self.assertEqual(self.store.get(0),before)
        self.world.packet(0x21c,struct.pack('<IBHHHB',0x21c,0,4208,3696,0,1))
        self.assertEqual(self.store.get(0)['battle_mode'],1)
        self.world.packet(0x238,struct.pack('<IBB',0x238,0,0))
        self.assertEqual(self.store.get(0)['battle_mode'],1)
        self.assertEqual(self.sent,[])

    def test_retargeted_long_paths_do_not_interrupt_or_save_destination_early(self):
        self.sent.clear()
        for x,y,path in ((4208,3696,[(4300,3800),(4600,4000)]),
                         (4270,3750,[(4300,3900),(4000,4100)]),
                         (4250,3850,[(4100,4000)])):
            self.world.packet(0x231,move_action(x,y,path))
            saved=self.store.get(0)
            self.assertEqual((saved['x'],saved['y']),(x,y))
        self.assertEqual(self.sent,[])
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4100,4000,0))
        saved=self.store.get(0)
        self.assertEqual((saved['x'],saved['y']),(4100,4000))
        self.assertTrue(any('movement_observed' in line for line in self.logs))

    def test_bad_paths_and_truncated_creation_are_rejected(self):
        valid=creation()
        self.assertEqual(parse_creation(valid),(0,'아케인',APPEARANCE))
        for size in range(len(valid)):
            with self.subTest(size=size), self.assertRaises(ProtocolError): parse_creation(valid[:size])
        before=copy.deepcopy(self.character)
        invalid=[move_action(x=8160),move_action(path=[(1,9000)]),move_action()+b'X',
                 struct.pack('<Iiii',0x239,-1,3,0)]
        for payload in invalid:
            with self.assertRaises(ProtocolError): self.world.packet(struct.unpack_from('<I',payload)[0],payload)
        self.assertEqual(self.character,before)

    def test_training_cooldown_reward_respawn_and_recovery(self):
        self.assertEqual((TRAINING_CREATURE,self.world.target['creature'],self.world.target['name']),
                         (205,205,'닭'))
        old_id=self.world.target['object_id']
        self.world.attack()
        self.assertEqual(self.world.target['hp'],33)
        self.world.attack()
        self.assertEqual(self.world.target['hp'],33)
        for _ in range(5):
            self.now+=1; self.world.attack(old_id)
        self.assertNotIn(old_id,self.world.targets)
        saved=self.store.get(0)
        self.assertEqual((saved['kills'],saved['experience']),(1,10))
        self.now+=7; self.world.tick(); self.assertNotIn(old_id,self.world.targets)
        self.now+=1; self.world.tick()
        replacement=next(row for row in self.world.targets.values() if row['spawn_key']=='K07/fowl/01')
        self.assertGreater(replacement['object_id'],old_id)
        from arcane.world_protocol import spawn,batch
        self.assertIn(batch(self.world.player_id,[spawn(replacement,live=True)]),self.sent)
        self.world.character.update(x=1,y=1)
        hp=replacement['hp']; self.now+=1; self.world.attack(replacement['wire_id'])
        self.assertEqual(self.world.targets[replacement['wire_id']]['hp'],hp)  # Out of range.
        self.world.command('!home'); self.world.command('!train')
        self.now+=1; self.world.attack(replacement['wire_id'])
        self.world.command('!heal')
        self.assertEqual(self.store.get(0)['hp'],72)
        for command in ('!help','!save','!stats','!where','!unknown','안녕하세요'):
            self.world.command(command)  # All output must also encode in CP949.

    def test_mouse_attack_and_idle_regeneration(self):
        target_id=self.world.target['object_id']
        payload=(struct.pack('<IHH',0x231,4208,3696)+b'\0\x19\x01O\x01\x05Y'
                 +struct.pack('<I',target_id)+b'\x19\0\x19')
        self.world.packet(0x231,payload)
        self.assertEqual(self.world.target['hp'],33)
        self.assertEqual(self.character['hp'],69)
        self.now=10; self.world.tick()
        self.assertEqual(self.store.get(0)['hp'],72)

    def test_initial_entry_blocks_world_mutations_until_group_barrier(self):
        fresh=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append,
                         lambda:self.now,wall_clock=lambda:1000+self.now)
        fresh.enter(); self.sent.clear()
        before=copy.deepcopy(fresh.character); target=copy.deepcopy(fresh.target)
        for opcode,payload in ((0x231,move_action(4300,3800)),
                               (0x231,target_action(1,target['object_id'])),
                               (0x21c,struct.pack('<IBHHHB',0x21c,0,4300,3800,0,0)),
                               (0x239,struct.pack('<Iiii',0x239,4300,3800,0))):
            fresh.packet(opcode,payload)
        for command in ('!attack','!heal','!home','!train','!go K08'):
            fresh.command(command)
        self.now=20; fresh.tick()
        self.assertEqual(fresh.character,before)
        self.assertEqual(fresh.target,target)
        self.assertEqual(fresh.cooldowns,{})
        self.assertEqual(self.store.get(0),before)
        fresh.packet(0x370,struct.pack('<IH',0x370,0xffff))
        fresh.packet(0x239,struct.pack('<Iiii',0x239,4300,3800,0))
        self.assertEqual(self.store.get(0)['x'],4300)

    def test_unsupported_actions_leave_position_target_and_save_unchanged(self):
        target_id=self.world.target['object_id']
        self.sent.clear(); before=copy.deepcopy(self.character)
        target=copy.deepcopy(self.world.target)
        for packet in ([action_with_ids(kind,[target_id],4300,3800) for kind in (0,2,8,32)]
                       +[action_with_ids(1,ids,4300,3800) for ids in
                         ((target_id+999,),(target_id,target_id),())]
                       +[target_action(4,target_id,4300,3800)]):
            with self.subTest(packet=packet): self.world.packet(0x231,packet)
        self.assertEqual(self.character,before)
        self.assertEqual(self.world.target,target)
        self.assertEqual(self.store.get(0),before)
        self.assertFalse(any(frame[19]==0x14 for frame in self.sent))
        self.assertTrue(any('action_rejected' in line for line in self.logs))

    def test_sqlite_failure_does_not_publish_character_target_or_timers(self):
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4300,3800,0))
        self.character['hp']=30; self.store.save(self.character)
        self.now=10; self.sent.clear()
        before_db=self.store.get(0)
        original_save=self.store.save
        original_heal=self.store.heal_resources
        def fail(*_args): raise OSError('injected SQLite failure')
        self.store.save=fail
        self.store.heal_resources=fail
        try:
            operations=(lambda:self.world.packet(0x21c,struct.pack('<IBHHHB',0x21c,0,4310,3810,0,1)),
                        lambda:self.world.packet(0x239,struct.pack('<Iiii',0x239,4310,3810,0)),
                        lambda:self.world.packet(0x231,move_action(4310,3810)),
                        lambda:self.world.heal(),
                        lambda:self.world.command('!home'),
                        lambda:self.world.tick())
            for operation in operations:
                with self.subTest(operation=operation),self.assertRaises(OSError):
                    before=copy.deepcopy(self.character); target=copy.deepcopy(self.world.target)
                    timers=(self.world.last_hit,self.world.last_heal,copy.deepcopy(self.world.cooldowns),self.world.last_edge)
                    operation()
                self.assertEqual(self.character,before)
                self.assertEqual(self.world.target,target)
                self.assertEqual((self.world.last_hit,self.world.last_heal,self.world.cooldowns,self.world.last_edge),timers)
                self.assertEqual(self.sent,[])
                self.assertEqual(self.store.get(0),before_db)
        finally:
            self.store.save=original_save
            self.store.heal_resources=original_heal

    def test_send_failure_after_commit_is_recovered_by_relogin(self):
        def fail_send(_packet): raise ConnectionError('injected send failure')
        self.world.send=fail_send
        with self.assertRaises(ConnectionError): self.world.attack()
        saved=self.store.get(0)
        self.assertEqual((saved['hp'],self.character['hp'],self.world.target['hp']),(69,69,33))
        restored=LocalWorld(saved,CharacterStore(self.store.path),self.sent.append,self.logs.append,lambda:self.now)
        self.assertEqual((restored.character['hp'],restored.character['x']),(69,4208))
        # The target HP and player state are both durable after a send failure.
        self.assertEqual(restored.store.load_encounters(saved['id'],'K07')[0]['hp'],33)
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4300,3800,0))
        with self.assertRaises(ConnectionError): self.world.command('!home')
        self.assertEqual((self.store.get(0)['x'],self.character['x']),(4208,4208))

    def test_killing_hit_save_failure_preserves_target_and_respawn(self):
        target_id=self.world.target['wire_id']
        with self.store.connect() as db:
            db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(target_id,))
        self.world.install_encounters(self.store.load_encounters(self.character['id'],'K07'))
        before=copy.deepcopy(self.character); target=copy.deepcopy(self.world.target)
        original_attack=self.store.resolve_attack
        self.store.resolve_attack=lambda *_args: (_ for _ in ()).throw(OSError('injected kill save failure'))
        try:
            with self.assertRaises(OSError): self.world.attack()
        finally:
            self.store.resolve_attack=original_attack
        self.assertEqual(self.character,before)
        self.assertEqual(self.world.target,target)
        self.assertEqual(self.world.cooldowns,{})
        self.assertEqual(self.world.last_hit,-100)
        self.assertEqual(self.store.get(0),before)

    def test_send_failure_after_tick_keeps_saved_heal_and_timer(self):
        self.character['hp']=30; self.store.save(self.character)
        self.now=10
        self.world.send=lambda _packet: (_ for _ in ()).throw(ConnectionError('injected send failure'))
        with self.assertRaises(ConnectionError): self.world.tick()
        self.assertEqual((self.character['hp'],self.store.get(0)['hp'],self.world.last_heal),(35,35,10))

    def test_due_respawn_waits_for_successful_heal_save(self):
        self.character['hp']=30; self.store.save(self.character)
        target_id=self.world.target['wire_id']
        with self.store.connect() as db:
            db.execute("UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=? WHERE wire_id=?",
                       (1009_000,target_id))
        self.world.install_encounters(self.store.load_encounters(self.character['id'],'K07'))
        self.now=10
        original_save=self.store.save
        self.store.save=lambda _candidate: (_ for _ in ()).throw(OSError('injected heal failure'))
        try:
            with self.assertRaises(OSError): self.world.tick()
        finally:
            self.store.save=original_save
        self.assertNotIn(target_id,self.world.targets)
        self.assertEqual(self.world.last_heal,0)
        self.assertEqual(self.store.load_encounters(self.character['id'],'K07')[0]['wire_id'],target_id)
        self.assertEqual((self.character['hp'],self.store.get(0)['hp']),(30,30))

    def test_sqlite_abort_trigger_rolls_back_all_mutations_and_final_flush(self):
        self.world.packet(0x239,struct.pack('<Iiii',0x239,4300,3800,0))
        self.character['hp']=30; self.store.save(self.character)
        self.now=10; baseline=copy.deepcopy(self.character); db_before=self.store.get(0)
        target=copy.deepcopy(self.world.target)
        timers=(self.world.last_hit,self.world.last_heal,copy.deepcopy(self.world.cooldowns),self.world.last_edge)
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_update AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT, 'test abort'); END")
        operations=(lambda:self.world.packet(0x21c,struct.pack('<IBHHHB',0x21c,0,4310,3810,0,1)),
                    lambda:self.world.packet(0x239,struct.pack('<Iiii',0x239,4310,3810,0)),
                    lambda:self.world.packet(0x231,move_action(4310,3810)),
                    lambda:self.world.packet(0x231,target_action(1,self.world.target['object_id'],4300,3800)),
                    self.world.heal,lambda:self.world.command('!home'),self.world.tick)
        try:
            for operation in operations:
                with self.subTest(operation=operation),self.assertRaises(sqlite3.IntegrityError): operation()
                self.assertEqual(self.character,baseline)
                self.assertEqual(self.world.target,target)
                self.assertEqual((self.world.last_hit,self.world.last_heal,self.world.cooldowns,self.world.last_edge),timers)
                self.assertEqual(self.store.get(0),db_before)
        finally:
            with self.store.connect() as db: db.execute('DROP TRIGGER abort_update')
        self.world.save()  # Handler.finally must not resurrect a failed candidate.
        after_flush=self.store.get(0)
        self.assertEqual(tuple(after_flush[k] for k in ('map','x','y','z','hp','experience','kills','items')),
                         tuple(db_before[k] for k in ('map','x','y','z','hp','experience','kills','items')))

    def test_kill_send_failures_commit_reward_once(self):
        for failing_send in (1,2):
            with self.subTest(failing_send=failing_send):
                world=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append,
                                 lambda:self.now,wall_clock=lambda:1000+self.now)
                world.enter(); world.packet(0x370,struct.pack('<IH',0x370,0xffff))
                target_id=world.target['wire_id']
                with self.store.connect() as db:
                    db.execute('UPDATE encounters SET hp=5 WHERE wire_id=?',(target_id,))
                world.install_encounters(self.store.load_encounters(world.character['id'],'K07'))
                attempts=[]
                def send(_packet):
                    attempts.append(1)
                    if len(attempts)==failing_send: raise ConnectionError('injected send failure')
                world.send=send
                before=self.store.get(0)
                with self.assertRaises(ConnectionError): world.attack()
                world.save()
                after=self.store.get(0)
                self.assertEqual((after['kills']-before['kills'],after['experience']-before['experience']),(1,10))
                self.assertNotIn(target_id,world.targets)
                world.send=self.sent.append; world.attack(target_id)
                self.assertEqual(self.store.get(0)['kills'],after['kills'])


class MovementSpeedTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=CharacterStore(Path(temp.name)/'speed.sqlite3')
        c=self.store.claim_grant(self.store.create(0,'Speed',APPEARANCE)['id'])
        self.sent=[]
        self.world=LocalWorld(c,self.store,self.sent.append,lambda _:None)
        self.world.enter();self.world.packet(0x370,struct.pack('<IH',0x370,0xffff))
        self.sent.clear()

    def test_speed_is_session_only_idempotent_and_survives_map_ready(self):
        from arcane.world_protocol import batch,movement_speed_delta
        w=self.world;before=self.store.get(0)
        w.command('!speed 2')
        self.assertEqual(w.speed_bonus,3)
        self.assertEqual(self.sent[0],batch(w.player_id,[movement_speed_delta(w.player_id,3)]))
        self.sent.clear();w.command('!speed 2')
        self.assertEqual(len(self.sent),1)  # Status only; no stacked bonus.
        for arg in ('nan','inf','0','-1','999','2 3','2.5'):
            w.command('!speed '+arg)
            self.assertEqual(w.speed_multiplier,2)
        w.packet(0x21e,struct.pack('<IBB',0x21e,0,1))
        self.assertEqual(w.speed_bonus,6)
        w.command('!speed 4');self.assertEqual(w.speed_bonus,18)
        w.command('!speed reset');self.assertEqual(w.speed_bonus,0)
        self.assertEqual(self.store.get(0),before)
        w.command('!speed 3');w.command('!go K08')
        self.assertEqual(w.speed_bonus,0)
        w.packet(0x370,struct.pack('<IH',0x370,0xffff))
        self.assertEqual(w.speed_bonus,6)
        w.packet(0x370,struct.pack('<IH',0x370,0xffff))
        self.assertEqual(w.speed_bonus,6)
        reopened=LocalWorld(self.store.get(0),self.store,lambda _:None,lambda _:None)
        self.assertEqual(reopened.speed_multiplier,1)

    def test_original_wire_getter_and_reset_do_not_change_stats(self):
        import sys,runpy
        from arcane.world_protocol import movement_speed_delta,event
        probe=runpy.run_path(str(Path(__file__).resolve().parents[1]/
                                 'inspection/astra-first-skill/probe_skill_integration.py'))
        c,ch=probe['prepared'](self.world.character)
        p=c.actor;identity=ch['object_id'];before=c.write_actor()
        from native_codec import NativeCodec
        serializer=NativeCodec()
        self.assertEqual(serializer.player({8:(62,1),10:(3,2),12:(0,2)},address=0x455ea0),
                         movement_speed_delta(identity,3)[4:])
        self.assertEqual(c.call(0x483400,p),3)
        c.dispatch(identity,[movement_speed_delta(identity,3)])
        self.assertEqual(c.call(0x483400,p),6)
        c.dispatch(identity,[event(identity,0x0d,b'\x01'),movement_speed_delta(identity,3)])
        self.assertEqual(c.call(0x483400,p),12)
        c.dispatch(identity,[movement_speed_delta(identity,-6),event(identity,0x0d,b'\0')])
        self.assertEqual(c.call(0x483400,p),3)
        self.assertEqual(c.write_actor(),before)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'session.sqlite3'
        self.messages=[]; self.sockets=[]; self.server=None
        self.start()

    def start(self):
        self.server=create_server(port=0,logger=self.messages.append,save_path=self.path)

    def stop(self):
        for sock in self.sockets: sock.close()
        self.sockets=[]
        if self.server:
            self.server.shutdown(); self.server.server_close(); self.server=None

    def tearDown(self):
        self.stop(); self.temp.cleanup()

    def login(self):
        sock=socket.create_connection(self.server.server_address,timeout=3)
        self.sockets.append(sock)
        self.assertEqual(receive_wire(sock)[:6],bytes.fromhex('25 0a000000 44'))
        sock.sendall(LOGIN_WIRE)
        return sock,receive_wire(sock)

    def enter(self,sock,slot=0):
        sock.sendall(frame(b'#',struct.pack('<IB',0x21b,slot)))
        entry=receive_wire(sock)
        self.assertEqual(struct.unpack_from('<I',entry,5)[0],0x1204)
        saved=self.server.store.get(slot)
        self.assertEqual(struct.unpack_from('<H',entry,13)[0],
                         8 if saved['map']=='K07' else 1) # Player + four NPCs + encounters.
        receive_wire(sock) # Welcome message.
        sock.sendall(frame(b'#',struct.pack('<IH',0x370,0xffff)))
        return entry

    def test_inventory_map_use_over_tcp_and_after_server_restart(self):
        from test_map_item import use_map
        from arcane.world_protocol import map_inventory, map_item_id, open_map
        saved=self.server.store.create(0,'MapTest',APPEARANCE)
        inventory=map_inventory(saved)
        request=frame(b'#',use_map(map_item_id(saved)))
        sock,listing=self.login()
        self.assertNotIn(inventory,listing)  # Selection preview has no live bag IDs.
        entry=self.enter(sock)
        self.assertIn(map_inventory(self.server.store.get(0)),entry)
        granted=self.server.store.get(0)
        for byte in request: sock.sendall(bytes([byte]))
        self.assertEqual(receive_wire(sock),open_map(saved['object_id']))
        sock.sendall(request+request)
        for _ in range(2):
            self.assertEqual(receive_wire(sock),open_map(saved['object_id']))
        self.assertEqual(self.server.store.get(0),granted)
        self.stop(); self.start()
        other,listing=self.login()
        self.assertNotIn(inventory,listing)
        self.assertIn(map_inventory(self.server.store.get(0)),self.enter(other))
        other.sendall(request)
        self.assertEqual(receive_wire(other),open_map(saved['object_id']))
        other.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!지도')))
        self.assertEqual(receive_wire(other),open_map(saved['object_id']))
        self.assertTrue(any('map_open_sent' in line for line in self.messages))

    def test_map_drag_slot_survives_tcp_reconnect_and_server_restart(self):
        from test_map_item import pick_map,place_map,use_map
        from arcane.world_protocol import map_inventory,map_item_id,open_map
        c=self.server.store.create(0,'DragTCP',APPEARANCE)
        sock,_=self.login(); self.enter(sock)
        sock.sendall(frame(b'#',pick_map(c)))
        self.assertEqual(receive_wire(sock)[19],0x20)
        sock.sendall(frame(b'#',place_map(c,2,10)))
        self.assertEqual(receive_wire(sock)[19],0x0e)
        self.stop(); self.start()
        saved=self.server.store.get(0)
        self.assertEqual((saved['map_container'],saved['map_slot']),(2,10))
        other,_=self.login(); entry=self.enter(other)
        self.assertIn(map_inventory(saved,2),entry)
        other.sendall(frame(b'#',use_map(map_item_id(saved))))
        self.assertEqual(receive_wire(other),open_map(saved['object_id']))

    def test_map_travel_save_and_reconnect_to_destination(self):
        sock,_=self.login(); sock.sendall(frame(b'#',creation())); receive_wire(sock)
        self.enter(sock)
        sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!go K08')))
        load=receive_wire(sock); population=receive_wire(sock)
        self.assertEqual(struct.unpack_from('<I',load,5)[0],0x21f)
        self.assertEqual(struct.unpack_from('<I',population,5)[0],0x1204)
        self.assertEqual(self.server.store.get(0)['map'],'K07')
        sock.sendall(frame(b'#',struct.pack('<Iiii',0x239,123,456,0))
                     +frame(b'#',struct.pack('<IH',0x370,0xffff)))
        self.assertIn('진입 및 위치 저장 완료'.encode('cp949'),receive_wire(sock))
        self.stop(); self.start()
        other,listing=self.login()
        self.assertIn(b'K08',listing)
        self.enter(other)
        saved=self.server.store.get(0)
        self.assertEqual((saved['map'],saved['x'],saved['y']),('K08',4144,2992))
        other.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!home')))
        self.assertEqual(struct.unpack_from('<I',receive_wire(other),5)[0],0x21f)
        receive_wire(other)
        other.sendall(frame(b'#',struct.pack('<IH',0x370,0xffff)))
        receive_wire(other)
        self.assertEqual(self.server.store.get(0)['map'],'K07')

    def test_disconnect_during_map_load_keeps_source_save(self):
        sock,_=self.login(); sock.sendall(frame(b'#',creation())); receive_wire(sock)
        self.enter(sock)
        sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!go K08')))
        receive_wire(sock); receive_wire(sock)
        self.stop(); self.start()
        saved=self.server.store.get(0)
        self.assertEqual((saved['map'],saved['x'],saved['y']),('K07',4208,3696))

    def test_create_play_disconnect_restart_relogin(self):
        sock,listing=self.login(); self.assertEqual(listing,EMPTY_LIST_WIRE)
        sock.sendall(frame(b'#',creation()))
        created=receive_wire(sock)
        self.assertIn('아케인'.encode('cp949'),created)
        self.enter(sock)
        sock.sendall(frame(b'#',struct.pack('<Iiii',0x239,4320,3800,0))
                     +frame(b'#',struct.pack('<I',0x320)+cstring('!save')))
        self.assertIn('저장했습니다'.encode('cp949'),receive_wire(sock))
        self.stop(); self.start()
        other,listing=self.login()
        self.assertIn('아케인'.encode('cp949'),listing)
        self.enter(other)
        saved=self.server.store.get(0)
        self.assertEqual((saved['x'],saved['y'],saved['appearance']),(4320,3800,APPEARANCE))
        self.assertTrue(any('character_flushed' in m for m in self.messages))

    def test_movement_reports_do_not_echo_before_chat_barrier_and_survive_relogin(self):
        sock,_=self.login(); sock.sendall(frame(b'#',creation())); receive_wire(sock)
        self.enter(sock)
        # Chat reply is an ordered TCP barrier, so no timing-based silence test.
        sock.sendall(frame(b'#',move_action(path=[(4300,3800),(4600,4000)]))
                     +frame(b'#',struct.pack('<IBHHHB',0x21c,0,4300,3800,0,0))
                     +frame(b'#',struct.pack('<Iiii',0x239,4600,4000,0))
                     +frame(b'#',struct.pack('<I',0x320)+cstring('!where')))
        reply=receive_wire(sock)
        self.assertEqual(reply[19],0x3c)  # No move/position echo preceding the reply.
        self.assertIn(b'K07 (4600, 4000, 0)',reply)
        self.stop(); self.start()
        other,_=self.login(); self.enter(other)
        saved=self.server.store.get(0)
        self.assertEqual((saved['x'],saved['y']),(4600,4000))

    def test_training_hit_survives_server_restart_and_relogin(self):
        sock,_=self.login(); sock.sendall(frame(b'#',creation())); receive_wire(sock)
        self.enter(sock)
        saved=self.server.store.get(0)
        target_id=self.server.store.load_encounters(saved['id'],'K07')[0]['wire_id']
        sock.sendall(frame(b'#',target_action(1,target_id)))
        self.assertEqual(receive_wire(sock)[19],0x0b) # Native hit reactions include HP.
        receive_wire(sock) # Training message.
        self.assertEqual(self.server.store.get(0)['hp'],saved['hp']-3)
        self.stop(); self.start()
        other,_=self.login(); self.enter(other)
        self.assertEqual(self.server.store.get(0)['hp'],saved['hp']-3)
        self.assertEqual(self.server.store.load_encounters(saved['id'],'K07')[0]['hp'],33)

    def test_tcp_sqlite_abort_then_final_flush_keeps_prior_save(self):
        sock,_=self.login(); sock.sendall(frame(b'#',creation())); receive_wire(sock)
        self.enter(sock); before=self.server.store.get(0)
        with self.server.store.connect() as db:
            db.execute("CREATE TRIGGER abort_update AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT, 'test abort'); END")
        original_save=self.server.store.save
        def fail_once_then_unblock(character):
            try: return original_save(character)
            except sqlite3.IntegrityError:
                with self.server.store.connect() as db: db.execute('DROP TRIGGER abort_update')
                raise
        self.server.store.save=fail_once_then_unblock
        sock.sendall(frame(b'#',struct.pack('<Iiii',0x239,4300,3800,0)))
        self.assertIn('저장 파일'.encode('cp949'),receive_wire(sock))
        self.stop(); self.start()
        other,_=self.login(); self.enter(other)
        saved=self.server.store.get(0)
        self.assertEqual(tuple(saved[k] for k in ('x','y','z','hp','experience','kills')),
                         tuple(before[k] for k in ('x','y','z','hp','experience','kills')))
        self.assertTrue(any('save_error type=IntegrityError' in line for line in self.messages))
        self.assertTrue(any('character_flushed' in line for line in self.messages))

    def test_duplicate_session_and_character_deletion_do_not_erase_save(self):
        first,_=self.login(); first.sendall(frame(b'#',creation())); receive_wire(first)
        self.enter(first)
        second,_=self.login()
        second.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
        self.assertIn('이미 접속 중'.encode('cp949'),receive_wire(second))
        second.sendall(frame(b'#',struct.pack('<IB',0x237,0)))
        self.assertIn('아직 복원되지 않은 기능'.encode('cp949'),receive_wire(second))
        self.assertEqual(len(self.server.store.list()),1)

    def test_shutdown_flushes_active_session(self):
        sock,_=self.login(); sock.sendall(frame(b'#',creation())); receive_wire(sock)
        self.enter(sock)
        # Keep the client socket open, as when a launcher shuts down first.
        self.server.shutdown(); self.server.server_close(); self.server=None
        self.assertTrue(any('character_flushed' in m for m in self.messages))


if __name__=='__main__': unittest.main(verbosity=2)
