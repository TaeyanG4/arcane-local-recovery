"""Durable local NPC quest and quote transactions on disposable saves."""
import sqlite3
import struct
import tempfile
import unittest
import re
import socket
from contextlib import closing
from pathlib import Path

from arcane.arcane_protocol import cstring, frame
from arcane.character_store import CharacterStore, GOLD_LIMIT, MEAT_ID, QUEST_KEY, SaveError
from arcane.local_probe import create_server
from arcane.local_world import LocalWorld, NPC_ALIASES
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import APPEARANCE, target_action


class NpcEconomyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'world.sqlite3'
        self.store=CharacterStore(self.path)
        self.character=self.store.create(0,'Test',APPEARANCE)
        self.character=self.store.claim_grant(self.character['id'])
        self.sent=[]; self.logs=[]; self.now=0.0
        self.world=LocalWorld(self.character,self.store,self.sent.append,self.logs.append,
                              clock=lambda:self.now,wall_clock=lambda:1000+self.now)
        self.world.enter()
        self.world.packet(0x370,struct.pack('<IH',0x370,0xffff))
        self.sent.clear()

    def mutate(self,sql,params=()):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute(sql,params)
            db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',
                       (self.character['id'],))
        self.world.character.update(self.store.get(0))

    def add_meat(self,count):
        ids=[]
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            used={r[0] for r in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',
                                           (self.character['id'],))}
            for _ in range(count):
                slot=next(i for i in range(42) if i not in used)
                used.add(slot)
                wire_id=self.store._allocate_wire_id(db)
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                    VALUES(?,?,?,?,0,?,0)''',(wire_id,self.character['id'],MEAT_ID,1,slot))
                ids.append(wire_id)
            db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',
                       (self.character['id'],))
        self.world.character.update(self.store.get(0))
        return ids

    def database_state(self):
        with self.store.connect() as db:
            return tuple(tuple(tuple(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid'))
                         for table in ('characters','items','quest_progress','trade_receipts','item_allocator'))

    def talk(self,name):
        row=next(r for r in self.world.npc_rows if r['npc_key']==NPC_ALIASES[name])
        # Prepare proximity in this economy fixture; native walking is tested separately.
        self.world.commit(dict(self.world.character,x=row['x'],y=row['y'],z=row['z']))
        self.world.command('!talk '+name)
        self.assertIsNotNone(self.world.interaction)

    def test_quest_turnin_once_and_restart(self):
        ids=self.add_meat(3)
        self.talk('조교')
        self.world.command('!quest accept')
        self.world.command('!quest turnin')
        saved=self.store.get(0)
        self.assertEqual(saved['gold'],750)
        self.assertFalse(any(i['definition_id']==MEAT_ID for i in saved['items']))
        quest,meat,pending=self.store.quest_status(saved['id'])
        self.assertEqual((quest['state'],quest['reward_gold'],meat,pending),('completed',750,0,0))
        self.assertTrue(quest['completion_receipt'])
        wire=b''.join(self.sent)
        for wire_id in ids:
            self.assertIn(struct.pack('<IBI',self.world.player_id,0x22,wire_id),wire)
        self.world.command('!quest turnin')
        self.assertEqual(self.store.get(0)['gold'],750)
        restarted=CharacterStore(self.path)
        self.assertEqual(restarted.get(0)['gold'],750)
        self.assertEqual(restarted.quest_status(saved['id'])[0]['state'],'completed')

    def test_buy_refill_then_whole_stack_sale_then_new_stack(self):
        self.mutate('UPDATE characters SET gold=750 WHERE id=?',(self.character['id'],))
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE items SET quantity=2 WHERE wire_id=?',(potion['wire_id'],))
        self.talk('켈리')
        self.world.command('!shop 켈리')
        quote=self.world.interaction['quote']
        self.world.command(f'!buy {quote["token"]} 2')
        saved=self.store.get(0)
        self.assertEqual(saved['gold'],700)
        self.assertEqual(next(i for i in saved['items'] if i['definition_id']==191)['quantity'],4)
        self.assertEqual(next(i for i in saved['items'] if i['definition_id']==191)['wire_id'],potion['wire_id'])
        self.assertEqual(self.store.trade_receipt(saved['id'],quote['token'])['gold_delta'],-50)
        self.world.command(f'!buy {quote["token"]} 2')
        self.assertEqual(self.store.get(0)['gold'],700)
        self.world.command('!sell 포션')
        sale=self.world.interaction['quote']
        self.world.command(f'!sell {sale["token"]}')
        self.assertEqual(self.store.get(0)['gold'],740)
        self.assertFalse(any(i['definition_id']==191 for i in self.store.get(0)['items']))
        self.world.command('!shop 켈리')
        fresh=self.world.interaction['quote']
        self.assertNotEqual(fresh['stock_wire_id'],potion['wire_id'])
        self.world.command(f'!buy {fresh["token"]} 2')
        saved=self.store.get(0)
        new=next(i for i in saved['items'] if i['definition_id']==191)
        self.assertEqual((saved['gold'],new['quantity'],new['slot']),(690,2,1))
        self.assertNotEqual(new['wire_id'],potion['wire_id'])

    def test_olga_sale_is_one_use_and_context_expires(self):
        self.add_meat(4)
        self.talk('올가')
        self.world.command('!sell 닭고기')
        quote=self.world.interaction['quote']
        self.world.command(f'!sell {quote["token"]}')
        self.assertEqual(self.store.get(0)['gold'],8)
        self.assertEqual(self.store.quest_status(self.character['id'])[1],3)
        self.world.command(f'!sell {quote["token"]}')
        self.assertEqual(self.store.get(0)['gold'],8)
        self.now+=31
        self.world.tick()
        self.assertIsNone(self.world.interaction)
        self.world.command('!sell 닭고기')
        self.assertEqual(self.store.get(0)['gold'],8)

    def test_native_action2_opens_only_owned_nearby_peaceful_context(self):
        npc=next(r for r in self.world.npc_rows if r['npc_key']=='K07/instructor')
        self.world.packet(0x231,target_action(2,npc['wire_id']))
        self.assertEqual(self.world.interaction['wire_id'],npc['wire_id'])
        self.assertEqual(self.store.quest_status(self.character['id'])[0],None)
        self.world.close_interaction()
        self.world.packet(0x231,target_action(2,99999999))
        self.assertIsNone(self.world.interaction)
        self.world.commit(dict(self.world.character,x=5000,y=4000))
        self.world.packet(0x231,target_action(2,npc['wire_id']))
        self.assertIsNone(self.world.interaction)

    def test_quest_and_trade_sql_abort_leave_wallet_items_and_receipts_unchanged(self):
        self.add_meat(3)
        self.talk('조교')
        self.world.command('!quest accept')
        before=self.store.get(0)
        with self.store.connect() as db:
            db.execute('''CREATE TRIGGER fail_quest BEFORE UPDATE ON quest_progress
                BEGIN SELECT RAISE(ABORT,'quest-failure'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            self.world.command('!quest turnin')
        self.assertEqual(self.store.get(0),before)
        self.assertEqual(self.world.character,before)
        with self.store.connect() as db: db.execute('DROP TRIGGER fail_quest')
        self.world.command('!quest turnin')
        self.talk('켈리')
        self.world.command('!shop 켈리')
        # Starter stack is full; use a temporary partial count to make a quote.
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE items SET quantity=3 WHERE wire_id=?',(potion['wire_id'],))
        self.world.command('!shop 켈리')
        quote=self.world.interaction['quote']
        before=self.store.get(0)
        with self.store.connect() as db:
            db.execute('''CREATE TRIGGER fail_receipt BEFORE INSERT ON trade_receipts
                BEGIN SELECT RAISE(ABORT,'receipt-failure'); END''')
        with self.assertRaises(sqlite3.IntegrityError):
            self.world.command(f'!buy {quote["token"]} 1')
        self.assertEqual(self.store.get(0),before)
        self.assertEqual(self.world.character,before)

    def test_send_failure_occurs_after_durable_turnin(self):
        self.add_meat(3)
        self.talk('조교')
        self.world.command('!quest accept')
        self.world.send=lambda data: (_ for _ in ()).throw(OSError('send failed'))
        with self.assertRaises(OSError): self.world.command('!quest turnin')
        saved=self.store.get(0)
        self.assertEqual(saved['gold'],750)
        self.assertEqual(self.world.character,saved)
        self.assertEqual(self.store.quest_status(saved['id'])[0]['state'],'completed')

    def test_full_fowl_quest_potion_and_surplus_sale_survives_restart(self):
        self.talk('조교')
        self.world.command('!quest accept')

        def kill_fowl():
            target=next(t for t in self.world.targets.values() if t['definition_id']==205)
            for _ in range(10):
                if target['wire_id'] not in self.world.targets: break
                self.now+=1
                self.world.attack(target['wire_id'])
            self.assertNotIn(target['wire_id'],self.world.targets)
            corpse=self.store.load_corpses(self.character['id'],'K07',self.world.epoch_ms())
            corpse=next(row for row in corpse if row['wire_id']==target['wire_id'])
            self.world.corpse_stock_request(corpse['wire_id'])
            loot=corpse['loot_wire_id']
            self.world.packet(0x23e,struct.pack('<IBIIIII',0x23e,0,loot,loot,135,0,corpse['wire_id']))
            self.world.packet(0x232,struct.pack('<IBIIBBBB',0x232,0,loot,0x7fffffff,0,0,0,1))

        kill_fowl(); kill_fowl()
        self.now+=9
        self.world.tick()
        kill_fowl()
        self.assertEqual(self.store.quest_status(self.character['id'])[1],3)
        # Opening a corpse ends the old NPC interaction; speak to him again.
        self.talk('조교')
        self.world.command('!quest turnin')
        self.assertEqual(self.store.get(0)['gold'],750)

        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.world.commit(dict(self.world.character,hp=1))
        self.world.use_potion(potion['wire_id'])
        self.assertEqual((self.world.character['hp'],next(i for i in self.world.character['items']
                         if i['definition_id']==191)['quantity']),(65,4))
        self.talk('켈리')
        self.world.command('!shop 켈리')
        quote=self.world.interaction['quote']
        self.world.command(f'!buy {quote["token"]} 1')
        self.assertEqual(self.store.get(0)['gold'],725)
        self.world.commit(dict(self.world.character,x=4208,y=3696,z=0))
        kill_fowl()
        self.assertEqual(self.store.quest_status(self.character['id'])[1],1)
        self.talk('올가')
        self.world.command('!sell 닭고기')
        sale=self.world.interaction['quote']
        self.world.command(f'!sell {sale["token"]}')
        restarted=CharacterStore(self.path)
        saved=restarted.get(0)
        self.assertEqual(saved['gold'],733)
        self.assertEqual(next(i for i in saved['items'] if i['definition_id']==191)['quantity'],5)
        self.assertEqual(restarted.quest_status(saved['id'])[0]['state'],'completed')
        self.assertEqual(restarted.quest_status(saved['id'])[1:],(0,0))
        self.assertEqual(restarted.materialize_pending_loot(saved['id'],saved['revision'],10)[1],[])

    def test_v4_migration_backs_up_before_adding_economy(self):
        before=self.store.get(0)
        encounters=self.store.load_encounters(before['id'],'K07')
        with self.store.connect() as db:
            for table in ('trade_receipts','quest_progress','npc_instances'):
                db.execute(f'DROP TABLE {table}')
            db.execute('ALTER TABLE characters DROP COLUMN gold')
            db.execute('PRAGMA user_version=4')
        reopened=CharacterStore(self.path)
        after=reopened.get(0)
        self.assertEqual(after['gold'],0)
        for key in ('id','map','x','y','hp','revision','items'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual(reopened.load_encounters(before['id'],'K07'),encounters)
        backups=list((self.path.parent/'backups').glob('*.sqlite3'))
        self.assertEqual(len(backups),1)
        with closing(sqlite3.connect(backups[0])) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],4)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertNotIn('gold',[row[1] for row in db.execute('PRAGMA table_info(characters)')])
        self.assertEqual(len(reopened.ensure_npcs(before['id'],'K07')),4)

    def test_v4_migration_failure_rolls_back_gold_and_new_tables(self):
        with self.store.connect() as db:
            for table in ('trade_receipts','quest_progress','npc_instances'):
                db.execute(f'DROP TABLE {table}')
            db.execute('ALTER TABLE characters DROP COLUMN gold')
            db.execute('CREATE VIEW npc_instances AS SELECT 1 AS occupied')
            db.execute('PRAGMA user_version=4')
        with self.assertRaises(SaveError): CharacterStore(self.path)
        with self.store.connect() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],4)
            self.assertNotIn('gold',[row['name'] for row in db.execute('PRAGMA table_info(characters)')])
            self.assertEqual(db.execute("SELECT type FROM sqlite_master WHERE name='npc_instances'").fetchone()[0],'view')
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='quest_progress'").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='trade_receipts'").fetchone())
        self.assertEqual(len(list((self.path.parent/'backups').glob('*.sqlite3'))),1)

    def test_stale_and_duplicate_quotes_cannot_trade(self):
        self.mutate('UPDATE characters SET gold=1000 WHERE id=?',(self.character['id'],))
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE items SET quantity=2 WHERE wire_id=?',(potion['wire_id'],))
        self.talk('켈리')
        self.world.command('!shop 켈리')
        stale=self.world.interaction['quote']['token']
        self.world.commit(dict(self.world.character,x=self.world.character['x']+1))
        before=self.database_state()
        self.world.command(f'!buy {stale} 1')
        self.assertEqual(self.database_state(),before)
        self.world.command('!shop 켈리')
        quote=self.world.interaction['quote']
        self.assertNotEqual(quote['token'],stale)
        self.world.command(f'!buy {quote["token"]} 0')
        self.world.command(f'!buy {quote["token"]} 5')
        self.assertIsNotNone(self.world.interaction['quote'])
        self.assertEqual(self.store.get(0)['gold'],1000)
        self.world.command(f'!buy {quote["token"]} 2')
        committed=self.database_state()
        self.world.command(f'!buy {quote["token"]} 2')
        self.assertEqual(self.database_state(),committed)
        self.talk('올가')
        committed=self.database_state()  # Includes the fixture's move to Olga.
        self.world.command(f'!buy {quote["token"]} 1')
        self.assertEqual(self.database_state(),committed)

    def test_cp949_superscript_quantity_is_rejected_without_trade(self):
        self.mutate('UPDATE characters SET gold=500 WHERE id=?',(self.character['id'],))
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE items SET quantity=3 WHERE wire_id=?',(potion['wire_id'],))
        self.talk('켈리'); self.world.command('!shop 켈리')
        token=self.world.interaction['quote']['token']
        before=self.database_state()
        payload=struct.pack('<I',0x320)+cstring(f'!buy {token} ²')
        self.assertTrue(self.world.packet(0x320,payload))
        self.assertEqual(self.database_state(),before)
        self.assertEqual(self.world.interaction['quote']['token'],token)
        self.assertIn('견적번호 수량'.encode('cp949'),self.sent[-1])
        self.world.command(f'!buy {token} 1')
        self.assertEqual(self.store.get(0)['gold'],475)

    def test_full_bag_allows_refill_but_blocks_new_stack(self):
        self.mutate('UPDATE characters SET gold=1000 WHERE id=?',(self.character['id'],))
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE items SET quantity=3 WHERE wire_id=?',(potion['wire_id'],))
        self.add_meat(40)
        self.assertEqual(len([i for i in self.world.character['items'] if i['container']==0]),42)
        self.talk('켈리'); self.world.command('!shop 켈리')
        quote=self.world.interaction['quote']
        self.assertEqual(quote['maximum'],2)
        self.world.command(f'!buy {quote["token"]} 2')
        self.assertEqual((self.store.get(0)['gold'],next(i for i in self.store.get(0)['items']
                          if i['wire_id']==potion['wire_id'])['quantity']),(950,5))
        self.mutate('DELETE FROM items WHERE wire_id=?',(potion['wire_id'],))
        self.add_meat(1)
        self.world.command('!shop 켈리')
        self.assertIsNone(self.world.interaction['quote'])
        before=self.database_state()
        with self.assertRaises(SaveError):
            self.store.buy_potion(self.character['id'],self.world.character['revision'],
                                  'fullbag',1,None,123456789,
                                  next(r['wire_id'] for r in self.world.npc_rows if r['npc_key']=='K07/pharmacist'))
        self.assertEqual(self.database_state(),before)

    def test_no_gold_ready_or_peaceful_context_cannot_purchase(self):
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE items SET quantity=4 WHERE wire_id=?',(potion['wire_id'],))
        pharmacy=next(r['wire_id'] for r in self.world.npc_rows if r['npc_key']=='K07/pharmacist')
        self.world.ready=False
        self.world.packet(0x231,target_action(2,pharmacy))
        self.world.command('!talk 켈리')
        self.assertIsNone(self.world.interaction)
        self.world.ready=True
        self.world.commit(dict(self.world.character,battle_mode=1))
        self.world.command('!talk 켈리')
        self.assertIsNone(self.world.interaction)
        self.world.commit(dict(self.world.character,battle_mode=0))
        self.talk('켈리')
        self.world.command('!shop 켈리')
        self.assertIsNone(self.world.interaction['quote'])
        self.mutate('UPDATE characters SET gold=24 WHERE id=?',(self.character['id'],))
        self.world.command('!shop 켈리')
        self.assertIsNone(self.world.interaction['quote'])
        before=self.database_state()
        with self.assertRaises(SaveError):
            self.store.buy_potion(self.character['id'],self.world.character['revision'],
                                  'nogold',1,potion['wire_id'],123456789,pharmacy)
        self.assertEqual(self.database_state(),before)

    def test_stock_ids_share_allocator_with_npcs_items_and_encounters(self):
        owner=self.character['id']
        other=self.store.create(1,'Second',APPEARANCE)
        self.store.ensure_encounters(other['id'],'K07')
        self.store.ensure_npcs(other['id'],'K07')
        with self.store.connect() as db:
            visible={row[0] for table in ('items','encounters','npc_instances')
                     for row in db.execute(f'SELECT wire_id FROM {table}')}
        stock=self.store.reserve_stock_id(owner,self.world.character['revision'])
        self.assertNotIn(stock,visible)
        self.assertNotEqual(stock,self.store.reserve_stock_id(owner,self.world.character['revision']))
        with self.store.connect() as db:
            self.assertGreater(db.execute('SELECT next_item_id FROM item_allocator').fetchone()[0],stock)

    def test_foreign_npc_item_gold_limits_and_drag_are_rejected(self):
        other=self.store.create(1,'Other',APPEARANCE)
        foreign_npc=next(r for r in self.store.ensure_npcs(other['id'],'K07')
                         if r['npc_key']=='K07/instructor')['wire_id']
        self.world.packet(0x231,target_action(2,foreign_npc))
        self.assertIsNone(self.world.interaction)
        with self.assertRaises(SaveError):
            self.store.accept_quest(self.character['id'],self.world.character['revision'],foreign_npc)
        meats=self.add_meat(3)
        self.talk('조교')
        self.world.command('!quest accept')
        self.world.held_item=dict(next(i for i in self.world.character['items'] if i['wire_id']==meats[0]))
        before=self.database_state()
        self.world.command('!quest turnin')
        self.assertEqual(self.database_state(),before)
        self.assertIsNone(self.world.held_item)
        self.assertIsNone(self.world.interaction)
        self.talk('조교')
        self.mutate('UPDATE characters SET gold=? WHERE id=?',(GOLD_LIMIT-749,self.character['id']))
        before=self.database_state()
        self.world.command('!quest turnin')
        self.assertEqual(self.database_state(),before)
        self.mutate('UPDATE characters SET gold=? WHERE id=?',(GOLD_LIMIT,self.character['id']))
        self.talk('올가'); self.world.command('!sell 닭고기')
        sale=self.world.interaction['quote']
        before=self.database_state()
        self.world.command(f'!sell {sale["token"]}')
        self.assertEqual(self.database_state(),before)
        with self.assertRaises(SaveError):
            self.store.sell_item(self.character['id'],self.world.character['revision'],'foreign',
                                 'K07/food',meats[0],1,foreign_npc)
        foreign_item=next(i for i in self.store.get(1)['items'] if i['definition_id']==803)
        with self.assertRaises(SaveError):
            self.store.sell_item(self.character['id'],self.world.character['revision'],'foreign2',
                                 'K07/food',foreign_item['wire_id'],1,
                                 next(r['wire_id'] for r in self.world.npc_rows if r['npc_key']=='K07/food'))

    def test_sql_abort_at_each_economy_write_preserves_all_rows(self):
        self.add_meat(3)
        self.talk('조교')
        owner=self.character['id']
        npc=next(r['wire_id'] for r in self.world.npc_rows if r['npc_key']=='K07/instructor')
        def abort(trigger,operation):
            before=self.database_state()
            with self.store.connect() as db:
                db.execute(f"CREATE TRIGGER fail_step {trigger} BEGIN SELECT RAISE(ABORT,'step'); END")
            try:
                with self.assertRaises(sqlite3.IntegrityError): operation()
                self.assertEqual(self.database_state(),before)
            finally:
                with self.store.connect() as db: db.execute('DROP TRIGGER fail_step')
        abort('BEFORE INSERT ON quest_progress',
              lambda:self.store.accept_quest(owner,self.world.character['revision'],npc))
        updated,_=self.store.accept_quest(owner,self.world.character['revision'],npc)
        self.world.character.update(updated)
        for trigger in ('BEFORE DELETE ON items WHEN OLD.definition_id=135',
                        'BEFORE UPDATE ON quest_progress',
                        'BEFORE UPDATE ON characters'):
            with self.subTest(step=trigger):
                abort(trigger,lambda:self.store.turnin_quest(owner,self.world.character['revision'],npc))
        self.talk('켈리')
        pharmacy=next(r['wire_id'] for r in self.world.npc_rows if r['npc_key']=='K07/pharmacist')
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE characters SET gold=1000 WHERE id=?',(owner,))
        self.mutate('UPDATE items SET quantity=3 WHERE wire_id=?',(potion['wire_id'],))
        for trigger in ('BEFORE UPDATE ON items WHEN NEW.definition_id=191',
                        'BEFORE UPDATE ON characters',
                        'BEFORE INSERT ON trade_receipts'):
            with self.subTest(step=trigger):
                abort(trigger,lambda:self.store.buy_potion(owner,self.world.character['revision'],
                            'refillstep',1,potion['wire_id'],120000000,pharmacy))
        self.mutate('DELETE FROM items WHERE wire_id=?',(potion['wire_id'],))
        for trigger in ('BEFORE INSERT ON items WHEN NEW.definition_id=191',
                        'BEFORE INSERT ON trade_receipts'):
            with self.subTest(step='new stack '+trigger):
                abort(trigger,lambda:self.store.buy_potion(owner,self.world.character['revision'],
                            'newstackstep',1,None,120000001,pharmacy))
        self.talk('올가')
        food=next(r['wire_id'] for r in self.world.npc_rows if r['npc_key']=='K07/food')
        meat=next(i for i in self.world.character['items'] if i['definition_id']==135)
        for trigger in ('BEFORE DELETE ON items WHEN OLD.definition_id=135',
                        'BEFORE UPDATE ON characters',
                        'BEFORE INSERT ON trade_receipts'):
            with self.subTest(step=trigger):
                abort(trigger,lambda:self.store.sell_item(owner,self.world.character['revision'],
                            'sellstep','K07/food',meat['wire_id'],1,food))

    def test_send_failure_after_buy_or_sell_reconnects_to_committed_state(self):
        self.mutate('UPDATE characters SET gold=1000 WHERE id=?',(self.character['id'],))
        potion=next(i for i in self.world.character['items'] if i['definition_id']==191)
        self.mutate('UPDATE items SET quantity=3 WHERE wire_id=?',(potion['wire_id'],))
        self.talk('켈리'); self.world.command('!shop 켈리')
        quote=self.world.interaction['quote']
        self.world.send=lambda _: (_ for _ in ()).throw(OSError('send failed'))
        with self.assertRaises(OSError): self.world.command(f'!buy {quote["token"]} 1')
        bought=CharacterStore(self.path).get(0)
        self.assertEqual((bought['gold'],next(i for i in bought['items']
                          if i['definition_id']==191)['quantity']),(975,4))
        self.assertIsNotNone(self.store.trade_receipt(bought['id'],quote['token']))
        self.world.save()
        reconnect=LocalWorld(self.store.get(0),self.store,self.sent.append,self.logs.append,
                             clock=lambda:self.now,wall_clock=lambda:1000+self.now)
        reconnect.enter(); reconnect.packet(0x370,struct.pack('<IH',0x370,0xffff))
        reconnect.command('!talk 켈리'); reconnect.command('!sell 포션')
        sale=reconnect.interaction['quote']
        reconnect.send=lambda _: (_ for _ in ()).throw(OSError('send failed'))
        with self.assertRaises(OSError): reconnect.command(f'!sell {sale["token"]}')
        saved=CharacterStore(self.path).get(0)
        self.assertEqual(saved['gold'],1015)
        self.assertFalse(any(i['definition_id']==191 for i in saved['items']))
        self.assertIsNotNone(self.store.trade_receipt(saved['id'],sale['token']))
        reconnect.save()
        self.assertEqual(CharacterStore(self.path).get(0),self.store.get(0))


class NpcTcpTests(unittest.TestCase):
    def test_command_quest_and_purchase_survive_server_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'tcp.sqlite3'
            store=CharacterStore(path)
            c=store.create(0,'TcpNpc',APPEARANCE)
            store.claim_grant(c['id'])
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                for slot in range(2,5):
                    wire_id=store._allocate_wire_id(db)
                    db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                        VALUES(?,?,135,1,0,?,0)''',(wire_id,c['id'],slot))
                db.execute('UPDATE items SET quantity=3 WHERE owner_id=? AND definition_id=191',(c['id'],))
                db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',(c['id'],))
            messages=[]; server=create_server(port=0,logger=messages.append,save_path=path)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock); sock.sendall(LOGIN_WIRE); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                receive_wire(sock); receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IH',0x370,0xffff)))
                def command(text,frames):
                    sock.sendall(frame(b'#',struct.pack('<I',0x320)+cstring(text)))
                    return [receive_wire(sock) for _ in range(frames)]
                command('!talk 조교',2)
                command('!quest accept',1)
                command('!quest turnin',2)
                self.assertEqual(server.store.get(0)['gold'],750)
                sock.sendall(frame(b'#',struct.pack('<Iiii',0x239,2683,4701,0)))
                command('!talk 켈리',2)
                quote=command('!shop 켈리',1)[0]
                token=re.search(rb'!?buy ([0-9a-f]{8}) ',quote).group(1).decode('ascii')
                command(f'!buy {token} 1',2)
                self.assertEqual(server.store.get(0)['gold'],725)
            finally:
                if sock: sock.close()
                server.shutdown(); server.server_close()
            restarted=create_server(port=0,logger=messages.append,save_path=path)
            try:
                saved=restarted.store.get(0)
                self.assertEqual(saved['gold'],725)
                self.assertEqual(next(i for i in saved['items'] if i['definition_id']==191)['quantity'],4)
                self.assertEqual(restarted.store.quest_status(saved['id'])[0]['state'],'completed')
                self.assertIsNotNone(restarted.store.trade_receipt(saved['id'],token))
            finally:
                restarted.shutdown(); restarted.server_close()


if __name__=='__main__': unittest.main(verbosity=2)
