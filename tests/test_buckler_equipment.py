"""Buckler 113 save, session, and original x86 boundaries on disposable state."""
import json
import socket
import sqlite3
import struct
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from arcane.arcane_protocol import cstring, frame
from arcane.character_store import (BUCKLER_GRANT_KEY, BUCKLER_ID, CharacterStore,
                             ITEM_ID_START, QUEST_KEY, SaveError)
from arcane.local_world import LocalWorld
from arcane.local_probe import Handler, create_server
from arcane.skill_rules import POINTS
from native_codec import ARC, BUF, NativeCodec, OBJ
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import APPEARANCE, target_action
import test_native_protocol
from arcane.world_protocol import (ITEMS, UNASSIGNED_ID, batch, equipment_item_body,
                            event, live_item_add, map_item_id, serialize_player)

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'inspection/equipment-research'))
import probe_equipment

READY=struct.pack('<IH',0x370,0xffff)


def pickup(item,player,count=1):
    return struct.pack('<IBIIIII',0x23e,0,item['wire_id'],item['wire_id'],
                       item['definition_id'],count,player)


def place(item,destination,slot,source,other=UNASSIGNED_ID,operation=0):
    return struct.pack('<IBIIBBBB',0x232,0,item['wire_id'],other,
                       operation,destination,slot,source)


class BucklerStoreWorldTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'buckler.sqlite3'
        self.store=CharacterStore(self.path)
        self.character=self.store.create(0,'Buckler',APPEARANCE)
        self.character=self.store.claim_grant(self.character['id'])
        self.sent=[]; self.logs=[]; self.now=0.0
        self.world=LocalWorld(self.character,self.store,self.sent.append,self.logs.append,
                              clock=lambda:self.now,wall_clock=lambda:1000+self.now)
        self.world.enter(); self.world.packet(0x370,READY); self.sent.clear()

    def rows(self):
        with self.store.connect() as db:
            return tuple(tuple(tuple(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid'))
                         for table in ('characters','items','inventory_grants','item_allocator',
                                       'quest_progress','encounters','kill_claims','trade_receipts'))

    def complete_quest(self):
        owner=self.character['id']
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for slot in (2,3,4):
                wire_id=self.store._allocate_wire_id(db)
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                    VALUES(?,?,135,1,0,?,0)''',(wire_id,owner,slot))
            db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',(owner,))
        self.world.character.update(self.store.get(0))
        self.world.command('!talk 조교')
        self.world.command('!quest accept')
        self.world.command('!quest turnin')
        self.assertEqual(self.store.quest_status(owner)[0]['state'],'completed')

    def claim(self):
        self.complete_quest()
        self.sent.clear()
        self.world.command('!quest reward')
        item=next(row for row in self.store.get(0)['items'] if row['definition_id']==BUCKLER_ID)
        self.assertEqual(self.sent[0],batch(self.world.player_id,
                                           [live_item_add(self.world.player_id,item)]))
        self.assertTrue(self.store.buckler_reward_claimed(item['owner_id']))
        return item

    def test_quest_reward_once_keeps_starters_and_reconnects(self):
        item=self.claim()
        saved=self.store.get(0)
        self.assertEqual((item['quantity'],item['container'],item['slot'],item['color']),
                         (1,0,2,5))
        self.assertEqual(item['origin_key'],BUCKLER_GRANT_KEY)
        base=2_000_000+saved['id']*32
        self.assertEqual({row['wire_id'] for row in saved['items'] if row['container']==1},
                         set(range(base,base+4)))
        self.assertEqual(saved['gold'],750)
        prior=self.rows()
        self.world.command('!quest reward')
        self.assertEqual(self.rows(),prior)
        reopened=CharacterStore(self.path)
        self.assertEqual(reopened.get(0)['items'],saved['items'])
        self.assertEqual(reopened.get(0)['gold'],750)

    def test_full_bag_and_sql_abort_do_not_consume_reward_or_allocator(self):
        self.complete_quest()
        owner=self.character['id']
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for slot in range(2,42):
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                    VALUES(?,?,135,1,0,?,0)''',(110_000_000+slot,owner,slot))
        self.world.character.update(self.store.get(0))
        npc=next(row for row in self.world.npc_rows if row['npc_key']=='K07/instructor')
        prior=self.rows()
        with self.assertRaises(SaveError):
            self.store.claim_buckler(owner,self.world.character['revision'],npc['wire_id'])
        self.assertEqual(self.rows(),prior)
        with self.store.connect() as db: db.execute('DELETE FROM items WHERE slot=41 AND owner_id=?',(owner,))
        self.world.character.update(self.store.get(0))
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_buckler BEFORE INSERT ON inventory_grants WHEN NEW.grant_key='local_quest_buckler_v1' BEGIN SELECT RAISE(ABORT,'reward'); END")
        prior=self.rows()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.claim_buckler(owner,self.world.character['revision'],npc['wire_id'])
        finally:
            with self.store.connect() as db: db.execute('DROP TRIGGER abort_buckler')
        self.assertEqual(self.rows(),prior)
        updated,item=self.store.claim_buckler(owner,self.world.character['revision'],npc['wire_id'])
        self.assertEqual(item['slot'],41)
        self.assertGreaterEqual(item['wire_id'],ITEM_ID_START)
        self.assertEqual(updated['revision'],self.world.character['revision']+1)

    def test_reward_rollback_at_allocator_item_ledger_and_revision(self):
        self.complete_quest()
        owner=self.character['id']; revision=self.world.character['revision']
        npc=next(row['wire_id'] for row in self.world.npc_rows if row['npc_key']=='K07/instructor')
        triggers=(
            "BEFORE UPDATE ON item_allocator",
            "BEFORE INSERT ON items WHEN NEW.definition_id=113",
            "BEFORE INSERT ON inventory_grants WHEN NEW.grant_key='local_quest_buckler_v1'",
            "BEFORE UPDATE ON characters WHEN NEW.revision>OLD.revision",
        )
        for phase in triggers:
            with self.subTest(phase=phase):
                with self.store.connect() as db:
                    db.execute(f"CREATE TRIGGER abort_reward {phase} BEGIN SELECT RAISE(ABORT,'reward'); END")
                before=self.rows()
                try:
                    with self.assertRaises(sqlite3.IntegrityError):
                        self.store.claim_buckler(owner,revision,npc)
                finally:
                    with self.store.connect() as db: db.execute('DROP TRIGGER abort_reward')
                self.assertEqual(self.rows(),before)

    def test_strength_14_rejects_and_15_accepts_equipment(self):
        item=self.claim()
        c=self.store.get(0)
        lower=list(APPEARANCE); lower[0]=14
        with self.store.connect() as db:
            db.execute('UPDATE characters SET appearance=?,revision=revision+1 WHERE id=?',
                       (json.dumps(lower),c['id']))
            db.execute('UPDATE base_stat_progress SET str_points=? WHERE owner_id=?',
                       (POINTS[14],c['id']))
        c=self.store.get(0)
        with self.assertRaises(SaveError):
            self.store.move_item(c['id'],c['revision'],item['wire_id'],(0,item['slot']),(1,17))
        self.assertEqual(next(row for row in self.store.get(0)['items'] if row['wire_id']==item['wire_id'])['container'],0)
        with self.store.connect() as db:
            db.execute('UPDATE characters SET appearance=?,revision=revision+1 WHERE id=?',
                       (json.dumps(APPEARANCE),c['id']))
            db.execute('UPDATE base_stat_progress SET str_points=? WHERE owner_id=?',
                       (POINTS[15],c['id']))
        c=self.store.get(0)
        equipped=self.store.move_item(c['id'],c['revision'],item['wire_id'],(0,item['slot']),(1,17))
        self.assertEqual(next(row for row in equipped['items'] if row['wire_id']==item['wire_id'])['slot'],17)
        with self.assertRaises(SaveError):
            self.store.move_item(c['id'],c['revision'],item['wire_id'],(1,17),(0,1))
        with self.assertRaises(SaveError):
            self.store.move_item(equipped['id'],equipped['revision'],item['wire_id'],(1,17),(2,20))
        with self.assertRaises(SaveError):
            self.store.move_item(equipped['id'],equipped['revision'],item['wire_id'],(1,17),(1,16))
        with self.assertRaises(SaveError):
            self.store.move_item(equipped['id'],equipped['revision'],item['wire_id'],(0,1),(0,2))
        self.assertEqual(CharacterStore(self.path).get(0)['items'],equipped['items'])

    def test_drag_equip_held_guard_and_exact_cancel(self):
        item=self.claim(); player=self.world.player_id
        self.world.commit(dict(self.world.character,hp=30))
        self.sent.clear()
        self.world.packet(0x23e,pickup(item,player,count=0))
        self.assertEqual(self.world.held_item['wire_id'],item['wire_id'])
        self.world.packet(0x232,place(item,1,17,1))
        equipped=self.store.get(0)
        self.assertEqual(next(row for row in equipped['items'] if row['wire_id']==item['wire_id'])['container'],1)
        self.assertIsNone(self.world.held_item)
        self.sent.clear()
        self.world.packet(0x23e,pickup(item,player))
        self.assertTrue(self.world.holding_buckler())
        before=self.rows(); self.sent.clear()
        self.world.command('!attack')
        self.world.packet(0x231,target_action(1,next(iter(self.world.targets))))
        self.world.command('!quest reward')
        self.world.command('!shop 켈리')
        self.world.command('!loot')
        self.world.command('!heal')
        self.world.command('!travel K08')
        self.world.command('!home')
        self.world.command('!map')
        self.now=11; self.world.tick()
        self.assertEqual(self.rows(),before)
        self.assertTrue(self.world.holding_buckler())
        self.assertIsNone(self.world.pending)
        self.sent.clear()
        self.world.packet(0x232,place(item,1,17,3))
        expected=batch(player,[event(player,0x39,struct.pack('<II',item['wire_id'],1)),
                               event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                                     UNASSIGNED_ID,113,1,player)),
                               event(player,0x0e,struct.pack('<IIBBBB',item['wire_id'],
                                     UNASSIGNED_ID,0,1,17,3))])
        self.assertEqual(self.sent,[expected])
        self.assertEqual(self.rows(),before)
        self.assertIsNone(self.world.held_item)
        self.world.packet(0x23e,pickup(item,player))
        self.world.packet(0x232,place(item,0,0,3))
        unequipped=self.store.get(0)
        self.assertEqual(next(row for row in unequipped['items'] if row['wire_id']==item['wire_id'])['container'],0)
        self.assertEqual(CharacterStore(self.path).get(0)['items'],unequipped['items'])

    def test_four_racing_reward_writers_commit_once(self):
        self.complete_quest()
        owner=self.character['id']; revision=self.world.character['revision']
        npc=next(row['wire_id'] for row in self.world.npc_rows if row['npc_key']=='K07/instructor')
        def claim_once(_):
            try: return self.store.claim_buckler(owner,revision,npc)[1]['wire_id']
            except SaveError: return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            result=list(pool.map(claim_once,range(4)))
        self.assertEqual(sum(value is not None for value in result),1)
        self.assertEqual(sum(row['definition_id']==BUCKLER_ID for row in self.store.get(0)['items']),1)

    def test_invalid_drag_occupied_slot_full_bag_and_move_abort(self):
        item=self.claim(); player=self.world.player_id
        before=self.rows()
        for rejected in (struct.pack('<IBIIIII',0x23e,0,item['wire_id'],item['wire_id'],
                                     105,1,player),
                         struct.pack('<IBIIIII',0x23e,0,item['wire_id'],item['wire_id'],
                                     113,1,player+1)):
            self.world.packet(0x23e,rejected)
            self.assertIsNone(self.world.held_item)
            self.assertEqual(self.rows(),before)
        for rejected in (place(item,1,16,1),place(item,1,17,3),
                         place(item,1,17,1,operation=1),
                         place(item,1,17,1,other=item['wire_id']),
                         place(item,2,20,1)):
            self.world.packet(0x23e,pickup(item,player))
            self.world.packet(0x232,rejected)
            self.assertIsNone(self.world.held_item)
            self.assertEqual(self.rows(),before)
        with self.store.connect() as db:
            db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key)
                VALUES(110000999,?,113,1,1,17,5,'synthetic_occupied')''',(item['owner_id'],))
        with self.assertRaises(SaveError):
            self.store.move_item(self.character['id'],self.world.character['revision'],
                                 item['wire_id'],(0,item['slot']),(1,17))
        with self.store.connect() as db: db.execute('DELETE FROM items WHERE wire_id=110000999')
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_equipment BEFORE UPDATE ON items WHEN NEW.definition_id=113 BEGIN SELECT RAISE(ABORT,'equipment'); END")
        before=self.rows()
        try:
            self.world.packet(0x23e,pickup(item,player))
            self.sent.clear()
            self.world.packet(0x232,place(item,1,17,1))
            self.assertEqual(self.rows(),before)
            self.assertIsNone(self.world.held_item)
            self.assertIn(struct.pack('<IB',player,0x39),self.sent[0])
        finally:
            with self.store.connect() as db: db.execute('DROP TRIGGER abort_equipment')
        self.world.packet(0x23e,pickup(item,player))
        self.world.packet(0x232,place(item,1,17,1))
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_unequip BEFORE UPDATE ON characters WHEN NEW.revision>OLD.revision BEGIN SELECT RAISE(ABORT,'unequip'); END")
        before=self.rows()
        try:
            self.world.packet(0x23e,pickup(item,player))
            self.sent.clear()
            self.world.packet(0x232,place(item,0,0,3))
            self.assertEqual(self.rows(),before)
            self.assertIsNone(self.world.held_item)
            self.assertIn(struct.pack('<IB',player,0x0e),self.sent[0])
        finally:
            with self.store.connect() as db: db.execute('DROP TRIGGER abort_unequip')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            used={row[0] for row in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',
                                               (item['owner_id'],))}
            for slot in range(42):
                if slot in used: continue
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                    VALUES(?,?,135,1,0,?,0)''',(110_100_000+slot,item['owner_id'],slot))
            db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',(item['owner_id'],))
        self.world.character.update(self.store.get(0))
        self.world.packet(0x23e,pickup(item,player))
        before=self.rows(); self.sent.clear()
        self.world.packet(0x232,place(item,0,0,3))
        self.assertEqual(self.rows(),before)
        self.assertIsNone(self.world.held_item)
        self.assertIn(struct.pack('<IB',player,0x39),self.sent[0])

    def test_pending_food_live_native_matches_full_reconnect_after_cancel(self):
        item=self.claim(); owner=item['owner_id']; player=self.world.player_id
        target=next(row for row in self.store.load_encounters(owner,'K07')
                    if row['definition_id']==205)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            used={row[0] for row in db.execute(
                'SELECT slot FROM items WHERE owner_id=? AND container=0',(owner,))}
            for slot in range(42):
                if slot not in used:
                    wire_id=self.store._allocate_wire_id(db)
                    db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,
                        container,slot,color) VALUES(?,?,135,1,0,?,0)''',
                        (wire_id,owner,slot))
            db.execute('''INSERT INTO kill_claims(owner_id,spawn_key,generation,
                defeated_wire_id,claimed_at_epoch_ms,experience_delta,drop_definition,
                drop_quantity,loot_state) VALUES(?,?,?,?,?,?,?,?,?)''',
                (owner,target['spawn_key'],target['generation'],target['wire_id'],
                 1_000_000,10,135,1,'pending'))
            db.execute('UPDATE characters SET name=?,revision=revision+1 WHERE id=?',
                       ('ReviewNpc',owner))
        self.world.character.update(self.store.get(0))
        self.assertEqual(sum(row['container']==0 for row in self.world.character['items']),42)

        native,_,_,_,_,_,ui,bag,_,equipment=probe_equipment.fixture(
            player_wire=serialize_player(self.world.character),
            registry_capacity=64,strict_cancel=True)
        native.put(0x533510,player)
        native.put(ui+0x11a8,OBJ+0xe000)
        from unicorn import UC_HOOK_CODE
        for address in (0x468f70,0x468ad0):
            native.uc.hook_add(UC_HOOK_CODE,lambda *args:native.ret(0),
                               begin=address,end=address)

        def apply_frame(wire):
            self.assertEqual(struct.unpack_from('<I',wire,5)[0],0x1203)
            payload=wire[9:]
            native.uc.mem_write(BUF,payload)
            native.put(ARC+0x14,1)
            native.put(ARC+0x24,BUF)
            native.put(ARC+0x28,BUF+len(payload))
            native.call(0x437350,0x58cc88,[ARC,0x1203])
            self.assertEqual(native.get(ARC+0x24),BUF+len(payload))

        native.call(0x481970,OBJ)
        pointer=native.get(bag+item['slot']*4)
        self.assertNotEqual(pointer,0)
        native.put(ui+0x1800,pointer)
        self.sent.clear(); self.world.packet(0x23e,pickup(item,player))
        self.assertEqual(len(self.sent),1)
        apply_frame(self.sent[0])
        self.sent.clear(); self.world.packet(0x232,place(item,1,17,1))
        self.assertEqual(len(self.sent),2)  # Placement, then pending food event 21.
        for wire in self.sent: apply_frame(wire)
        self.assertEqual(native.get(equipment+17*4),pointer)
        self.assertEqual(sum(row['container']==0 for row in self.world.character['items']),42)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT loot_state FROM kill_claims WHERE owner_id=?',
                                        (owner,)).fetchone()[0],'materialized')
        expected=serialize_player(self.world.character)
        self.assertEqual(len(expected),1350)
        self.assertEqual(probe_equipment.native_player(native),expected)

        native.put(ui+0x1800,pointer)
        self.sent.clear(); self.world.packet(0x23e,pickup(item,player))
        apply_frame(self.sent[0])
        native.put(OBJ+0xe000,1)
        for offset in (0x12e8,0x12f0,0x1800): native.put(ui+offset,pointer)
        before=self.rows(); self.sent.clear()
        self.world.packet(0x232,place(item,0,0,3))
        self.assertEqual(self.rows(),before)
        self.assertIsNone(self.world.held_item)
        self.assertEqual(self.sent[0],batch(player,[
            event(player,0x39,struct.pack('<II',item['wire_id'],1)),
            event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,
                                          113,1,player)),
            event(player,0x0e,struct.pack('<IIBBBB',item['wire_id'],UNASSIGNED_ID,
                                          0,1,17,3))]))
        apply_frame(self.sent[0])
        self.assertEqual(native.get(equipment+17*4),pointer)
        self.assertEqual(native.get(OBJ+0x48d8),9)
        self.assertEqual(native.call(0x481c70,OBJ),9)
        self.assertEqual(tuple(native.get(ui+offset) for offset in
                               (0x12e8,0x12f0,0x1800)),(0,0,0))
        reopened=CharacterStore(self.path).get(0)
        full_entry=serialize_player(reopened)
        NativeCodec().read_player(full_entry)
        self.assertEqual(probe_equipment.native_player(native),full_entry)

    def test_four_racing_equips_commit_once(self):
        item=self.claim()
        owner=item['owner_id']; revision=self.world.character['revision']
        def equip_once(_):
            try:
                self.store.move_item(owner,revision,item['wire_id'],
                                     (0,item['slot']),(1,17))
                return True
            except SaveError: return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            result=list(pool.map(equip_once,range(4)))
        self.assertEqual(result.count(True),1)
        self.assertEqual(next(row for row in self.store.get(0)['items']
                              if row['wire_id']==item['wire_id'])['container'],1)

    def test_equip_and_unequip_rollback_at_item_or_revision_write(self):
        item=self.claim()
        for source,destination in (((0,item['slot']),(1,17)),((1,17),(0,item['slot']))):
            for phase in ("BEFORE UPDATE ON items WHEN NEW.definition_id=113",
                          "BEFORE UPDATE ON characters WHEN NEW.revision>OLD.revision"):
                with self.subTest(source=source,phase=phase):
                    with self.store.connect() as db:
                        db.execute(f"CREATE TRIGGER abort_move {phase} BEGIN SELECT RAISE(ABORT,'move'); END")
                    before=self.rows(); c=self.store.get(0)
                    try:
                        with self.assertRaises(sqlite3.IntegrityError):
                            self.store.move_item(c['id'],c['revision'],item['wire_id'],source,destination)
                    finally:
                        with self.store.connect() as db: db.execute('DROP TRIGGER abort_move')
                    self.assertEqual(self.rows(),before)
            c=self.store.get(0)
            self.store.move_item(c['id'],c['revision'],item['wire_id'],source,destination)

    def test_combat_uses_committed_equipment_in_same_transaction(self):
        outcomes={}
        for equipped in (False,True):
            with self.subTest(equipped=equipped), tempfile.TemporaryDirectory() as directory:
                store=CharacterStore(Path(directory)/'combat.sqlite3')
                c=store.create(0,'Fighter',APPEARANCE)
                npc=next(row['wire_id'] for row in store.ensure_npcs(c['id'],'K07')
                         if row['npc_key']=='K07/instructor')
                with store.connect() as db:
                    db.execute('INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?,?,?)',
                               (c['id'],QUEST_KEY,'completed'))
                c,item=store.claim_buckler(c['id'],c['revision'],npc)
                if equipped:
                    c=store.move_item(c['id'],c['revision'],item['wire_id'],
                                      (0,item['slot']),(1,17))
                target=next(row for row in store.ensure_encounters(c['id'],'K07')
                            if row['definition_id']==205)
                c['hp']=3; store.save(c)
                with store.connect() as db:
                    db.execute("CREATE TRIGGER abort_guard BEFORE UPDATE ON encounters BEGIN SELECT RAISE(ABORT,'guard'); END")
                before=store.get(0)
                try:
                    with self.assertRaises(sqlite3.IntegrityError):
                        store.resolve_attack(c['id'],c['revision'],target['wire_id'],
                                             target['revision'],1_000_000)
                finally:
                    with store.connect() as db: db.execute('DROP TRIGGER abort_guard')
                self.assertEqual(store.get(0),before)
                result,updated,damage,drop,collapsed=store.resolve_attack(
                    c['id'],c['revision'],target['wire_id'],target['revision'],1_000_000)
                outcomes[equipped]=(result['hp'],updated['hp'],damage,collapsed,drop)
        self.assertEqual(outcomes[False][:4],(36,33,7,True))
        self.assertEqual(outcomes[True][:4],(1,33,7,False))

    def test_guarded_kill_rollback_at_encounter_claim_or_character_write(self):
        item=self.claim()
        c=self.store.move_item(self.character['id'],self.world.character['revision'],
                               item['wire_id'],(0,item['slot']),(1,17))
        target=next(row for row in self.store.load_encounters(c['id'],'K07')
                    if row['definition_id']==205)
        with self.store.connect() as db:
            db.execute('UPDATE encounters SET hp=1 WHERE owner_id=? AND spawn_key=?',
                       (c['id'],target['spawn_key']))
        target=next(row for row in self.store.load_encounters(c['id'],'K07')
                    if row['spawn_key']==target['spawn_key'])
        for phase in ("BEFORE UPDATE ON encounters",
                      "BEFORE INSERT ON kill_claims",
                      "BEFORE UPDATE ON characters WHEN NEW.revision>OLD.revision"):
            with self.subTest(phase=phase):
                with self.store.connect() as db:
                    db.execute(f"CREATE TRIGGER abort_attack {phase} BEGIN SELECT RAISE(ABORT,'attack'); END")
                before=self.rows()
                try:
                    with self.assertRaises(sqlite3.IntegrityError):
                        self.store.resolve_attack(c['id'],c['revision'],target['wire_id'],
                                                  target['revision'],1_000_000)
                finally:
                    with self.store.connect() as db: db.execute('DROP TRIGGER abort_attack')
                self.assertEqual(self.rows(),before)
        result,updated,damage,drop,collapsed=self.store.resolve_attack(
            c['id'],c['revision'],target['wire_id'],target['revision'],1_000_000)
        self.assertEqual((damage,updated['hp'],result['hp'],collapsed),(7,0,c['hp'],False))
        self.assertIsNone(drop)
        self.assertIsNotNone(self.store.load_corpses(c['id'],'K07',1_000_000)[0]['loot_wire_id'])


class BucklerNativeTests(unittest.TestCase):
    @staticmethod
    def player(buckler_container=0):
        c=test_native_protocol.NativeProtocolTests().character()
        a=c['appearance']; base=2_000_000+c['id']*32
        c['items']=[dict(wire_id=base+index,definition_id=definition,quantity=1,
                         container=1,slot=ITEMS[str(definition)]['slot'],color=color)
                    for index,(definition,color) in enumerate(((105,a[11]),(106,a[12]),
                                                                 (108,0),(614+a[5],a[6])))]
        c['items'].append(dict(wire_id=map_item_id(c),definition_id=803,
                               quantity=1,container=0,slot=0,color=0))
        c['items'].append(dict(wire_id=100_000_123,definition_id=113,quantity=1,
                               container=buckler_container,slot=1 if buckler_container==0 else 17,
                               color=5))
        return c

    def test_original_item_body_full_wire_and_preview(self):
        native=NativeCodec()
        for container in (0,1):
            with self.subTest(container=container):
                c=self.player(container)
                item=c['items'][-1]
                body=native.player({0x20:(5,2),0x22:(113,2),0x48:item['wire_id'],
                                    0x9c:(1,2),0x9e:(5,1),0xa6:(0xffff,2),
                                    0xa8:(0xffff,2)},address=0x46da20)
                self.assertEqual(len(body),29)
                self.assertEqual(equipment_item_body(item),body)
                native_preview=native.player({0x20:(5,2),0x22:(113,2),0x48:UNASSIGNED_ID,
                                              0x9c:(1,2),0x9e:(5,1),
                                              0xa6:(0xffff,2),0xa8:(0xffff,2)},address=0x46da20)
                self.assertEqual(equipment_item_body(item,preview=True),native_preview)
                helper=test_native_protocol.NativeProtocolTests(); helper.codec=NativeCodec()
                wire=serialize_player(c)
                self.assertEqual(len(wire),533)
                self.assertEqual(wire,helper.native_character(c))
                reader=NativeCodec(); reader.read_player(wire)
                bag=reader.get(OBJ+0x40c8); equipment=reader.get(OBJ+0x41b0)
                pointer=reader.get((bag+4) if container==0 else (equipment+17*4))
                self.assertEqual(reader.get(pointer+0x48),item['wire_id'])
                self.assertEqual(reader.uc.mem_read(pointer+0x9e,1),b'\x05')
                preview=serialize_player(c,preview=True)
                self.assertNotIn(struct.pack('<I',item['wire_id']),preview)

    def test_original_event21_move_pickup_and_three_event_cancel(self):
        c=self.player()
        item=c['items'].pop()
        native,_,player,_,_,_,ui,bag,_,equipment=probe_equipment.fixture(
            player_wire=serialize_player(c))
        from unicorn import UC_HOOK_CODE
        for address in (0x468f70,0x468ad0):
            native.uc.hook_add(UC_HOOK_CODE,lambda *args:native.ret(0),
                               begin=address,end=address)
        native.call(0x481970,OBJ)
        self.assertEqual(native.call(0x481c70,OBJ),1)
        try:
            probe_equipment.dispatch(native,player,[live_item_add(player,item)])
        except Exception as exc:
            from unicorn.x86_const import UC_X86_REG_EIP
            raise AssertionError((hex(native.uc.reg_read(UC_X86_REG_EIP)),native.recent)) from exc
        pointer=native.get(bag+4)
        self.assertNotEqual(pointer,0)
        self.assertEqual(native.get(pointer+0x48),item['wire_id'])
        self.assertEqual(native.get(pointer+0x98),OBJ+0x4048)
        self.assertEqual(native.call(0x4cca00,0x58cd28,[item['wire_id']]),pointer)
        observed=probe_equipment.native_player(native); expected=serialize_player(self.player())
        mismatch=next((index for index,(a,b) in enumerate(zip(observed,expected)) if a!=b),None)
        self.assertEqual(observed,expected,(len(observed),len(expected),mismatch,
                         observed[mismatch-8:mismatch+16].hex() if mismatch else None,
                         expected[mismatch-8:mismatch+16].hex() if mismatch else None))
        probe_equipment.dispatch(native,player,[event(player,0x20,
            struct.pack('<IIIII',item['wire_id'],item['wire_id'],113,1,player))])
        probe_equipment.dispatch(native,player,[event(player,0x0e,
            struct.pack('<IIBBBB',item['wire_id'],UNASSIGNED_ID,0,1,17,1))])
        self.assertEqual(native.get(equipment+17*4),pointer)
        self.assertEqual(native.get(pointer+0x98),OBJ+0x4130)
        self.assertEqual(native.get(OBJ+0x48d8),9)
        self.assertEqual(native.call(0x481c70,OBJ),9)
        self.assertEqual(probe_equipment.native_player(native),serialize_player(self.player(1)))
        probe_equipment.dispatch(native,player,[event(player,0x20,
            struct.pack('<IIIII',item['wire_id'],item['wire_id'],113,1,player))])
        self.assertEqual(native.get(OBJ+0x48d8),1)
        probe_equipment.dispatch(native,player,[
            event(player,0x39,struct.pack('<II',item['wire_id'],1)),
            event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,113,1,player)),
            event(player,0x0e,struct.pack('<IIBBBB',item['wire_id'],UNASSIGNED_ID,0,1,17,3))])
        self.assertEqual(native.get(equipment+17*4),pointer)
        self.assertEqual(native.get(OBJ+0x48d8),9)
        self.assertEqual(native.call(0x481c70,OBJ),9)
        self.assertEqual(tuple(native.get(ui+offset) for offset in (0x12e8,0x12f0,0x1800)),(0,0,0))
        self.assertEqual(probe_equipment.native_player(native),serialize_player(self.player(1)))
        probe_equipment.dispatch(native,player,[event(player,0x20,
            struct.pack('<IIIII',item['wire_id'],item['wire_id'],113,1,player))])
        self.assertEqual(native.get(OBJ+0x48d8),1)
        probe_equipment.dispatch(native,player,[event(player,0x0e,
            struct.pack('<IIBBBB',item['wire_id'],UNASSIGNED_ID,0,0,0,3))])
        self.assertEqual(native.get(bag+4),pointer)
        self.assertEqual(native.get(equipment+17*4),0)
        self.assertEqual(native.get(pointer+0x98),OBJ+0x4048)
        self.assertEqual(probe_equipment.native_player(native),serialize_player(self.player()))
        probe_equipment.dispatch(native,player,[event(player,0x20,
            struct.pack('<IIIII',item['wire_id'],item['wire_id'],113,1,player))])
        probe_equipment.dispatch(native,player,[
            event(player,0x39,struct.pack('<II',item['wire_id'],1)),
            event(player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,113,1,player))])
        self.assertEqual(native.get(OBJ+0x48d8),1)
        self.assertEqual(tuple(native.get(ui+offset) for offset in (0x12e8,0x12f0,0x1800)),(0,0,0))
        self.assertEqual(probe_equipment.native_player(native),serialize_player(self.player()))


class BucklerTcpTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'buckler-tcp.sqlite3'
        self.store=CharacterStore(self.path)
        self.character=self.store.create(0,'TcpShield',APPEARANCE)
        self.character=self.store.claim_grant(self.character['id'])
        self.messages=[]
        with self.store.connect() as db:
            db.execute('INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?,?,?)',
                       (self.character['id'],QUEST_KEY,'completed'))

    def grant(self):
        c=self.store.get(0)
        instructor=next(row['wire_id'] for row in self.store.ensure_npcs(c['id'],'K07')
                        if row['npc_key']=='K07/instructor')
        c,item=self.store.claim_buckler(c['id'],c['revision'],instructor)
        return item

    def start(self,fail_opcode=None,fail_send=0):
        server=create_server(port=0,logger=self.messages.append,save_path=self.path)
        if fail_opcode is not None:
            class FailingHandler(Handler):
                def game_packet(self,payload):
                    opcode=struct.unpack_from('<I',payload)[0]
                    if (self.world is not None and opcode==fail_opcode and
                            (opcode!=0x320 or b'!quest reward' in payload)):
                        original=self.world.send
                        sent=0
                        def fail(wire):
                            nonlocal sent
                            sent+=1
                            if sent==fail_send: raise OSError('injected TCP response failure')
                            original(wire)
                        self.world.send=fail
                    return super().game_packet(payload)
            server.RequestHandlerClass=FailingHandler
        return server

    def enter(self,server,ready=True):
        sock=socket.create_connection(server.server_address,timeout=3)
        receive_wire(sock)
        sock.sendall(LOGIN_WIRE); receive_wire(sock)
        sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
        entry=receive_wire(sock); receive_wire(sock)
        if ready: sock.sendall(frame(b'#',READY))
        return sock,entry

    def stop(self,server,sock):
        if sock is not None: sock.close()
        server.shutdown(); server.server_close()

    def relogin_snapshot(self,expect_pending=False):
        server=self.start()
        sock=None
        try:
            sock,entry=self.enter(server,ready=False)
            saved=server.store.get(0)
            self.assertIn(serialize_player(saved),entry)
            NativeCodec().read_player(serialize_player(saved))
            sock.sendall(frame(b'#',READY))
            if expect_pending:
                reply=receive_wire(sock)
                self.assertIn(struct.pack('<IB',saved['object_id'],0x21),reply)
                later=server.store.get(0)
                self.assertEqual(sum(row['origin_key'] is not None and
                                     row['origin_key'].startswith('kill:') for row in later['items']),1)
            return saved
        finally: self.stop(server,sock)

    def test_reward_first_and_result_send_failures_flush_then_relogin(self):
        for failure in (1,2):
            with self.subTest(send=failure):
                server=self.start(fail_opcode=0x320,fail_send=failure)
                sock=None
                try:
                    sock,_=self.enter(server)
                    sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!talk 조교')))
                    receive_wire(sock); receive_wire(sock)
                    sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring('!quest reward')))
                    if failure==2: receive_wire(sock)  # event21 reached the client.
                    self.assertEqual(sock.recv(1),b'')
                finally: self.stop(server,sock)
                self.assertTrue(any('character_flushed' in line for line in self.messages))
                saved=self.relogin_snapshot()
                bucklers=[row for row in saved['items'] if row['definition_id']==BUCKLER_ID]
                self.assertEqual(len(bucklers),1)
                self.assertEqual(bucklers[0]['container'],0)
                self.assertTrue(self.store.buckler_reward_claimed(saved['id']))
                # Each subcase uses the same DB; reset only the versioned reward
                # in this disposable fixture before the next failure injection.
                if failure==1:
                    with self.store.connect() as db:
                        db.execute('DELETE FROM items WHERE wire_id=?',(bucklers[0]['wire_id'],))
                        db.execute('DELETE FROM inventory_grants WHERE owner_id=? AND grant_key=?',
                                   (saved['id'],BUCKLER_GRANT_KEY))

    def test_equipment_reply_failure_keeps_committed_slot_on_relogin(self):
        item=self.grant()
        server=self.start(fail_opcode=0x232,fail_send=1)
        sock=None
        try:
            sock,_=self.enter(server)
            sock.sendall(frame(b'#',pickup(item,self.character['object_id'])))
            receive_wire(sock)
            sock.sendall(frame(b'#',place(item,1,17,1)))
            self.assertEqual(sock.recv(1),b'')
        finally: self.stop(server,sock)
        self.assertTrue(any('character_flushed' in line for line in self.messages))
        saved=self.relogin_snapshot()
        self.assertEqual(next(row for row in saved['items'] if row['wire_id']==item['wire_id'])['container'],1)

    def prepare_pending_full_bag(self):
        item=self.grant(); owner=item['owner_id']
        target=next(row for row in self.store.ensure_encounters(owner,'K07')
                    if row['definition_id']==205)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            used={row[0] for row in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',
                                               (owner,))}
            for slot in range(42):
                if slot in used: continue
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                    VALUES(?,?,135,1,0,?,0)''',(110_200_000+slot,owner,slot))
            db.execute('''INSERT INTO kill_claims(owner_id,spawn_key,generation,
                defeated_wire_id,claimed_at_epoch_ms,experience_delta,drop_definition,
                drop_quantity,loot_state) VALUES(?,?,?,?,?,?,?,?,?)''',
                (owner,target['spawn_key'],target['generation'],target['wire_id'],1_000_000,10,135,1,'pending'))
        return item

    def test_post_equip_pending_loot_send_and_sql_failures_recover(self):
        for failure in ('send','sql'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                self.path=Path(directory)/'pending.sqlite3'
                self.store=CharacterStore(self.path)
                self.character=self.store.create(0,'Pending',APPEARANCE)
                self.character=self.store.claim_grant(self.character['id'])
                with self.store.connect() as db:
                    db.execute('INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?,?,?)',
                               (self.character['id'],QUEST_KEY,'completed'))
                item=self.prepare_pending_full_bag()
                if failure=='sql':
                    with self.store.connect() as db:
                        db.execute("CREATE TRIGGER abort_pending_buckler BEFORE INSERT ON items WHEN NEW.origin_key LIKE 'kill:%' BEGIN SELECT RAISE(ABORT,'pending'); END")
                server=self.start(fail_opcode=0x232 if failure=='send' else None,
                                  fail_send=2 if failure=='send' else 0)
                sock=None
                try:
                    sock,_=self.enter(server)
                    sock.sendall(frame(b'#',pickup(item,self.character['object_id'])))
                    receive_wire(sock)
                    sock.sendall(frame(b'#',place(item,1,17,1)))
                    receive_wire(sock)  # placement committed and echoed.
                    if failure=='sql': receive_wire(sock)  # Handler reports the SQL failure.
                    self.assertEqual(sock.recv(1),b'')
                finally: self.stop(server,sock)
                if failure=='sql':
                    with self.store.connect() as db: db.execute('DROP TRIGGER abort_pending_buckler')
                saved=self.relogin_snapshot(expect_pending=failure=='sql')
                self.assertEqual(next(row for row in saved['items'] if row['wire_id']==item['wire_id'])['container'],1)
                pending=[row for row in saved['items'] if row['origin_key'] and row['origin_key'].startswith('kill:')]
                self.assertEqual(len(pending),1 if failure=='send' else 0)
                filled=self.store.get(0)
                self.assertEqual(sum(row['container']==0 for row in filled['items']),42)
                replies=[]
                resumed=LocalWorld(filled,self.store,replies.append,lambda _:None)
                resumed.enter(); resumed.packet(0x370,READY); replies.clear()
                resumed.packet(0x23e,pickup(item,filled['object_id']))
                replies.clear()
                resumed.packet(0x232,place(item,0,0,3))
                self.assertEqual(next(row for row in self.store.get(0)['items']
                                      if row['wire_id']==item['wire_id'])['container'],1)
                self.assertIn(struct.pack('<IB',filled['object_id'],0x0e),replies[0])
if __name__=='__main__': unittest.main(verbosity=2)
