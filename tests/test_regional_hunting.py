"""Version 0.4.0: regional storage, combat and sale; disposable saves only."""
from contextlib import closing, contextmanager
import hashlib
import socket
import sqlite3
import struct
import subprocess
import time
import unittest

import test_rust_migration as migration
import test_dungeon_campaign as campaign
import test_fireball as fireball
import test_monster_ai as monsters
import test_loot_economy as economy
import test_client_loot_shop as native
import test_magic_potion as potions
import test_rust_server as tcp
from arcane.arcane_protocol import FrameReader, frame
from arcane.field_catalog import FIELD_DIR
from test_rust_world import READY, pickup, place
from test_local_world import target_action
from test_native_menu import body_request, intent_request

UPGRADES={8:'dungeon',9:'campaign',10:'support',11:'medicine',12:'nutrition',13:'regional'}
FLAGS=(*campaign.FLAGS,'--regional-hunt')


class RegionalMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup
    store=campaign.CampaignWorldTests.store

    def filled(self):
        store=self.seed();store.ensure_encounters(1,'K07')
        self.run_command('migrate-nutrition-store')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            identity=db.execute('SELECT wire_id FROM encounters LIMIT 1').fetchone()[0]
            db.execute("INSERT INTO kill_claims VALUES(1,'existing',1,?,1000,10,135,1,'pending',NULL)",(identity,))
            db.execute("INSERT INTO corpses VALUES(?,1,'existing',1,'K07',205,4304,3696,0,110000000,31000)",(identity,))
            db.execute("INSERT INTO medicine_loot VALUES(1,'existing',1,492)")
            db.execute('INSERT INTO items VALUES(110000001,1,135,1,0,3,0,NULL)')
            db.execute('INSERT INTO medicine_items VALUES(110000001,493,1)')
            db.execute('INSERT INTO medicine_cooldowns VALUES(1,1202,1000,11000)')
            db.execute("INSERT INTO ability_effects VALUES(1,1200,2,'ACTIVE',1000,61000,1001)")
            db.execute('UPDATE character_nutrition SET pp=7,food_poisoned=1 WHERE owner_id=1')
            db.execute('UPDATE item_allocator SET next_item_id=110000002')
            db.commit()

    def test_versions_one_to_twelve_preserve_rows_backup_and_never_downgrade(self):
        for version in range(1,13):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3';self.seed(min(version,7))
                if version>=8:self.run_command('migrate-'+UPGRADES[version]+'-store')
                before=migration.snapshot(self.path,schema=True)
                result=self.run_command('migrate-regional-store')
                self.assertEqual((result['from_version'],result['to_version']),(version,13))
                self.check_backup(result['backup'],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=7:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
                self.assertEqual(len(self.store(dict(op='list'))[0]['ok']),2)
                for command in ('migrate-regional-store','migrate-nutrition-store','migrate-store'):
                    self.assertIsNone(self.run_command(command)['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_nonempty_children_effects_nutrition_and_ids_survive_parent_rebuild(self):
        self.filled();before=migration.snapshot(self.path,schema=True)
        result=self.run_command('migrate-regional-store');self.check_backup(result['backup'],before)
        after=migration.snapshot(self.path,schema=True)
        for key in before:
            if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
        self.assertEqual(self.store(dict(op='list'))[0]['ok'][0]['nutrition'],dict(pp=7,food_poisoned=True))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            db.execute('PRAGMA foreign_keys=ON')
            db.execute("DELETE FROM corpses WHERE spawn_key='existing'")
            db.execute("DELETE FROM kill_claims WHERE spawn_key='existing'")
            self.assertEqual(db.execute('SELECT * FROM medicine_loot').fetchall(),[])
            db.rollback()
        self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_empty_creation_and_new_corpse_loot_constraints(self):
        self.assertEqual(self.run_command('migrate-regional-store'),dict(from_version=0,to_version=13,backup=None,npc_owners=[]))
        self.path=self.root/'filled'/'save.sqlite3';self.filled();self.run_command('migrate-regional-store')
        with closing(sqlite3.connect(self.path)) as db:
            for kind in (150,161,162,181,201,205,209):
                db.execute('UPDATE corpses SET definition_id=?',(kind,))
            for kind in (169,220,0):
                with self.assertRaises(sqlite3.IntegrityError):db.execute('UPDATE corpses SET definition_id=?',(kind,))
            for kind in (135,2031,2033,2054):
                db.execute('UPDATE kill_claims SET drop_definition=?',(kind,))
            for sql in ('UPDATE kill_claims SET drop_definition=193','UPDATE kill_claims SET drop_quantity=2'):
                with self.assertRaises(sqlite3.IntegrityError):db.execute(sql)
            db.rollback()

    def test_custom_children_and_mid_ddl_failure_leave_entire_save_unchanged(self):
        cases=['CREATE TABLE kill_claims_v13(blocked INTEGER)']
        for table in ('corpses','kill_claims','medicine_loot'):
            cases.extend((f'CREATE INDEX custom_index ON {table}(owner_id)',
                f'CREATE TRIGGER custom_trigger AFTER DELETE ON {table} BEGIN SELECT 1; END',
                f'ALTER TABLE {table} ADD COLUMN custom INTEGER'))
        for index,sql in enumerate(cases):
            with self.subTest(sql=sql):
                self.path=self.root/str(index)/'save.sqlite3';self.filled()
                with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
                before=migration.snapshot(self.path,schema=True)
                raw=hashlib.sha256(self.path.read_bytes()).hexdigest()
                self.run_command('migrate-regional-store',success=False)
                self.assertEqual(migration.snapshot(self.path,schema=True),before)
                self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),raw)
                # Early schema rejection may precede a backup. An interrupted
                # rebuild must have a verified copy of the whole pre-DDL state.
                if index==0:
                    candidates=[p for p in (self.path.parent/'backups').glob('*.sqlite3')
                                if migration.snapshot(p,schema=True)==before]
                    self.assertEqual(len(candidates),1);self.check_backup(candidates[0],before)

    def test_forged_version_and_orphaned_child_are_refused_without_mutation(self):
        for name,sql in (('forged','PRAGMA user_version=13'),
                         ('orphan',"UPDATE medicine_loot SET spawn_key='absent'")):
            self.path=self.root/name/'save.sqlite3';self.filled()
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-regional-store',success=False)
            self.run_command('check-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)


class RegionalWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    store=campaign.CampaignWorldTests.store
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=monsters.MonsterWorldTests.pose
    brain=monsters.MonsterWorldTests.brain
    target_state=monsters.MonsterWorldTests.target_state
    movements=monsters.MonsterWorldTests.movements
    corpse=campaign.CampaignWorldTests.corpse
    take=campaign.CampaignWorldTests.take

    def setUp(self):
        fireball.FireballTests.setUp(self)
        result=subprocess.run([str(campaign.SERVER),'migrate-regional-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.rows=[]
        for name in ('I08','I09'):self.rows+=self.store(dict(op='ensure_encounters',owner=1,map=name))[0]['ok']

    def choose(self,kind,map_name='I08',hp=None):
        self.target=next(r for r in self.rows if r['definition_id']==kind and r['map']==map_name)
        self.sql('UPDATE characters SET map=?,x=?,y=?,z=0',(map_name,self.target['x'],self.target['y']))
        if hp is not None:self.sql('UPDATE encounters SET hp=? WHERE wire_id=?',(hp,self.target['wire_id']))

    @contextmanager
    def running(self,flags=FLAGS):
        with fireball.FireballTests.running(self,flags):yield

    def test_populations_stable_and_partial_or_custom_placements_refused(self):
        self.assertEqual(sorted(r['definition_id'] for r in self.rows),[150]*3+[201]*5)
        self.assertEqual(sorted(r['max_hp'] for r in self.rows),[64]*5+[150]*3)
        for name in ('I08','I09'):
            self.assertEqual(self.store(dict(op='ensure_encounters',owner=1,map=name))[0]['ok'],
                             [r for r in self.rows if r['map']==name])
        self.sql("DELETE FROM encounters WHERE spawn_key='I09/snake/01'")
        before=self.snapshot();self.assertIn('error',self.store(dict(op='ensure_encounters',owner=1,map='I09'))[0])
        self.assertEqual(self.snapshot(),before)
        self.sql("UPDATE encounters SET x=x+32 WHERE spawn_key='I08/lizard/01'")
        before=self.snapshot();self.assertIn('error',self.store(dict(op='ensure_encounters',owner=1,map='I08'))[0])
        self.assertEqual(self.snapshot(),before)

    def test_legacy_mode_hides_regional_population_and_schema12_cannot_seed(self):
        self.choose(150)
        with self.running(campaign.FLAGS):
            self.assertEqual(self.state['targets'],[])
            self.assertEqual(self.state['corpses'],[])
        old=self.path;self.path=self.path.with_name('old.sqlite3')
        from arcane.character_store import CharacterStore
        from test_rust_store import APPEARANCE
        CharacterStore(self.path).create(0,'이전버전',APPEARANCE)
        p=subprocess.run([str(campaign.SERVER),'migrate-nutrition-store','--save',str(self.path)],capture_output=True,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        before=self.snapshot();self.assertIn('error',self.store(dict(op='ensure_encounters',owner=1,map='I08'))[0])
        self.assertEqual(self.snapshot(),before);self.path=old

    def test_kill_manual_leather_loot_rollback_reconnect_and_respawn(self):
        self.choose(150,hp=1)
        with self.running():
            experience=self.state['character']['experience'];self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.state['character']['experience'],experience+38)
            self.assertFalse(any(i['definition_id']==2033 for i in self.state['character']['items']))
            self.sql("CREATE TRIGGER fail_leather BEFORE INSERT ON items WHEN NEW.definition_id=2033 BEGIN SELECT RAISE(ABORT,'leather'); END")
            before=self.snapshot();self.take(2033,quick=True);self.assertEqual(self.snapshot(),before)
            self.assertIsNone(self.state['held_item']);self.sql('DROP TRIGGER fail_leather')
            item=self.take(2033,quick=True)
            self.assertEqual(self.sql('SELECT definition_id,container,slot FROM items WHERE wire_id=?',(item,)),[(2033,2,20)])
            self.tick(30.1)
            revived=self.sql('SELECT wire_id,hp,generation FROM encounters WHERE spawn_key=?',(self.target['spawn_key'],))[0]
            self.assertNotEqual(revived[0],self.target['wire_id']);self.assertEqual(revived[1:],(150,2))
            self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.state['character']['experience'],experience+38)
        with self.running():
            self.assertEqual(sum(i['definition_id']==2033 for i in self.state['character']['items']),1)
            self.assertEqual(self.state['character']['experience'],experience+38)

    def test_snake_no_loot_empty_corpse_expires_and_new_generation_id(self):
        self.choose(201,'I09',hp=1)
        with self.running():
            experience=self.state['character']['experience'];self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.state['character']['experience'],experience+22)
            self.assertEqual(self.sql('SELECT drop_definition,drop_quantity,loot_state FROM kill_claims'),[(None,0,'none')])
            self.assertEqual(self.corpse()[1],None)
            self.tick(20.1)
            revived=self.sql('SELECT wire_id,hp,generation FROM encounters WHERE spawn_key=?',(self.target['spawn_key'],))[0]
            self.assertNotEqual(revived[0],self.target['wire_id']);self.assertEqual(revived[1:],(64,2))
            corpse_id=self.corpse()[0]
            expired=self.tick(10.1)
            self.assertFalse(any(c['wire_id']==corpse_id for c in self.state['corpses']))
            # Durable corpse/claim history remains; visibility alone expires.
            self.assertEqual(self.sql('SELECT count(*) FROM corpses WHERE wire_id=?',(corpse_id,)),[(1,)])
            self.assertTrue(expired['frames'])

    def test_late_kill_failure_preserves_reward_corpse_and_allocator(self):
        self.choose(150,hp=1)
        with self.running():
            self.sql("CREATE TRIGGER fail_regional BEFORE INSERT ON corpses BEGIN SELECT RAISE(ABORT,'corpse'); END")
            before=self.snapshot();self.assertIn('error',self.request('attack',target=self.target['wire_id']))
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_regional');self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.sql('SELECT drop_definition,experience_delta FROM kill_claims'),[(2033,38)])

    def test_chase_timed_damage_and_home_return_on_both_fields(self):
        for kind,name,damage in ((150,'I08',10),(201,'I09',5)):
            with self.subTest(kind=kind):
                self.choose(kind,name);x,y=self.target['x'],self.target['y']
                self.sql('UPDATE characters SET x=?,hp=60',(x+80,))
                with self.running():
                    self.tick(0);hp=self.state['character']['hp'];moved=False
                    for _ in range(100):
                        self.tick(.066);live=self.target_state()
                        moved|=(live['x'],live['y'])!=(x,y)
                        if self.state['character']['hp']<hp:break
                    self.assertTrue(moved);self.assertEqual(hp-self.state['character']['hp'],damage)
                    self.pose(x-700,y)
                    self.assertEqual(self.state['character']['map'],name)
                    for _ in range(120):self.tick(.1)
                    self.assertEqual(self.brain()['mode'],'idle')
                    self.assertEqual((self.target_state()['x'],self.target_state()['y']),(x,y))
                    self.assertEqual(self.sql('SELECT x,y FROM encounters WHERE wire_id=?',(self.target['wire_id'],)),[(x,y)])

    def test_moving_target_fireball_kill_uses_current_position_and_pending_loot_reloads(self):
        self.choose(150,hp=1);x,y=self.target['x'],self.target['y']
        self.sql('UPDATE characters SET x=?',(x+112,))
        with self.running():
            c=self.state['character'];self.packet(fireball.action(self.target['wire_id'],c['x'],c['y']))
            self.assertEqual(self.state['casting_target'],self.target['wire_id'])
            frames=[]
            for _ in range(55):
                frames+=self.tick(.066)['frames']
                if self.sql('SELECT count(*) FROM corpses')[0][0]:break
            self.assertEqual(self.sql('SELECT drop_definition,experience_delta FROM kill_claims'),[(2033,38)])
            corpse_id,loot_id,cx,cy=self.sql('SELECT wire_id,loot_wire_id,x,y FROM corpses')[0]
            self.assertNotEqual((cx,cy),(x,y));self.assertTrue(list(self.movements(frames)))
            self.pose(cx,cy)
            self.packet(struct.pack('<II',0x32c,corpse_id))
            self.packet(pickup(dict(wire_id=loot_id,definition_id=2033,quantity=1),corpse_id))
            self.assertIsNotNone(self.state['held_item'])
            self.assertEqual(self.sql('SELECT count(*) FROM items WHERE definition_id=2033'),[(0,)])
        # Disconnecting while holding the original corpse object cannot award
        # or discard it. The same reserved identity is available on re-entry.
        with self.running():
            self.assertIsNone(self.state['held_item'])
            self.assertEqual(self.corpse(),(corpse_id,loot_id))
            self.assertEqual(self.take(2033),loot_id)
            self.assertEqual(self.sql('SELECT count(*) FROM items WHERE definition_id=2033'),[(1,)])

    def test_entry_and_pharmacy_approach_remain_outside_aggro(self):
        for name,x,y in (('I08',3120,2896),('I09',7088,7024),('I09',5488,7232)):
            self.sql('UPDATE characters SET map=?,x=?,y=?',(name,x,y))
            with self.running():
                hp=self.state['character']['hp']
                for _ in range(30):self.tick(.1)
                self.assertEqual(self.state['character']['hp'],hp)
                self.assertTrue(all(b['mode']=='idle' for b in self.state['monsters'].values()))


class RegionalEconomyTests(unittest.TestCase):
    setUpClass=RegionalWorldTests.__dict__['setUpClass']
    store=RegionalWorldTests.store
    sql=RegionalWorldTests.sql
    snapshot=RegionalWorldTests.snapshot
    ok=RegionalWorldTests.ok
    packet=RegionalWorldTests.packet
    tick=RegionalWorldTests.tick
    choose=RegionalWorldTests.choose
    corpse=RegionalWorldTests.corpse
    take=RegionalWorldTests.take
    offer=economy.LootEconomyTests.offer
    request_sale=economy.LootEconomyTests.request_sale
    ack=economy.LootEconomyTests.ack

    def setUp(self):
        RegionalWorldTests.setUp(self)
        rows=self.store(dict(op='npcs',owner=1,map='K07'))[0]['ok']
        self.npcs={r['npc_key']:r for r in rows};self.npc=self.npcs['K07/general_store']

    def running(self,regional=True):
        return fireball.FireballTests.running(self,(*economy.FLAGS,'--regional-hunt') if regional else economy.FLAGS)

    def to_james(self):
        self.ok('command',text='home')
        self.packet(READY)
        self.ok('travel',destination='K07',direction=0,kind='teleport',point=[self.npc['x'],self.npc['y'],0])
        self.packet(READY)

    def test_hunted_leather_original_sale_price_cleanup_replay_and_reconnect(self):
        self.choose(150,hp=1)
        with self.running():
            self.ok('attack',target=self.target['wire_id']);item=self.take(2033)
            self.to_james();q,reply=self.offer();gold=self.state['character']['gold']
            h=native.LootHarness(2033,regional=True)
            h.c.put(h.loot+0x48,item);h.c.call(0x4c2b00,0x58dd1c,[h.loot])
            h.identity(self.state['character']['object_id'],self.npc['wire_id'])
            h.c.call(0x4c2b00,0x58dd1c,[native.OBJ])
            h.wallet(gold,q['revision']);h.open_sale()
            for raw in reply['frames']:h.feed(bytes.fromhex(raw))
            h.select();h.confirm();request=h.requests[-1]
            self.assertEqual(request,self.request_sale(q,2033))
            reply=self.packet(request)
            responses=[frame(m,b) for m,b in FrameReader().feed(b''.join(bytes.fromhex(r) for r in reply['frames']))]
            # The isolated shop harness handles close / inventory / re-arm.
            # Subsequent chat display needs a real UI and is checked as bytes.
            self.assertEqual([r[5:9] for r in responses[:3]],[b'SHOP',struct.pack('<I',0x1203),b'SHOP'])
            for raw in responses[:3]:h.feed(raw)
            self.assertEqual(h.phase(),0);self.assertEqual(h.c.get(h.player_bag+8),0)
            self.assertEqual(h.c.get(native.buy.STATE_VA+native.buy.GOLD),gold+13)
            self.assertEqual(self.state['character']['gold'],gold+13)
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
        with self.running():
            self.assertEqual(self.state['character']['gold'],gold+13)
            self.assertFalse(any(i['definition_id']==2033 for i in self.state['character']['items']))
        self.assertEqual(self.sql('SELECT definition_id,unit_price,gold_delta FROM trade_receipts'),[(2033,13,13)])

    def seed_leather(self):
        self.sql('INSERT INTO items VALUES(110000777,1,2033,1,0,2,0,NULL)')
        self.sql("UPDATE characters SET map='K07',x=?,y=?",(self.npc['x'],self.npc['y']))

    def test_legacy_sale_excludes_leather_and_forged_kind_cannot_change_price(self):
        self.seed_leather()
        with self.running(False):
            q,_=self.offer();self.assertNotIn('110000777',q['eligible']);before=self.snapshot()
            self.packet(self.request_sale(q,2033));self.assertEqual(self.snapshot(),before)
        with self.running():
            q,_=self.offer();self.assertIn('110000777',q['eligible']);before=self.snapshot()
            self.packet(economy.sell_wire(item=110000777,epoch=q['epoch'],npc=self.npc['wire_id'],definition=2031))
            self.assertEqual(self.snapshot(),before)

    def test_sale_late_failure_rolls_back_then_reconnect_and_retry_are_single_use(self):
        self.seed_leather()
        with self.running():
            q,_=self.offer();first=self.request_sale(q,2033)
            self.sql("CREATE TRIGGER fail_leather_sale BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'sale'); END")
            before=self.snapshot()
            self.assertIn('error',self.request('packet',hex=first.hex()))
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_leather_sale')
        # The TCP server closes a connection on an unhandled database error.
        # Reconnect before obtaining another single-use sale intent.
        with fireball.FireballTests.running(self,(*FLAGS,'--native-dialogue','--native-shop',
                '--native-sell','--native-potions','--loot-shop','--session','8')):
            before=self.snapshot();self.packet(first);self.assertEqual(self.snapshot(),before)
            q,_=self.offer()
            retry=self.request_sale(q,2033);self.packet(retry)
            self.assertEqual(self.sql('SELECT count(*) FROM trade_receipts'),[(1,)])
            self.assertEqual(self.sql('SELECT count(*) FROM items WHERE definition_id=2033'),[(0,)])
            before=self.snapshot();self.packet(retry);self.assertEqual(self.snapshot(),before)


class RegionalProgressionTests(unittest.TestCase):
    setUpClass=RegionalWorldTests.__dict__['setUpClass']
    setUp=RegionalEconomyTests.setUp
    sql=RegionalWorldTests.sql
    store=RegionalWorldTests.store
    ok=RegionalWorldTests.ok
    packet=RegionalWorldTests.packet
    tick=RegionalWorldTests.tick
    running=RegionalEconomyTests.running
    pose=monsters.MonsterWorldTests.pose
    to_james=RegionalEconomyTests.to_james
    offer=RegionalEconomyTests.offer
    request_sale=RegionalEconomyTests.request_sale
    ack=RegionalEconomyTests.ack

    def use(self,item):
        c=self.state['character']
        self.packet(potions.use_item(item['wire_id'],c['x'],c['y']))

    def rest(self,x,y):
        self.pose(x,y)
        for _ in range(40):
            c=self.state['character']
            if c['hp']>=c['base_levels'][3]*4:return
            self.tick(10.01)
        self.fail('safe resting did not restore HP')

    def hunt(self,key,drop_definition=None):
        target=next(t for t in self.state['targets'] if t['spawn_key']==key)
        generation=target['generation'];identity=target['wire_id']
        for _ in range(100):
            c=self.state['character']
            self.assertEqual(c['map'],target['map'],'normal hunt must not trigger rescue')
            self.pose(target['x']-32,target['y'])
            if c['hp']<30:
                potion=next(i for i in c['items'] if i['definition_id']==191)
                self.use(potion)
            if c['nutrition']['pp']<15:
                food=next((i for i in c['items'] if i['definition_id']==135 and 'germ' not in i),None)
                if food:self.use(food)
            self.ok('attack',target=identity)
            for _ in range(12):self.tick(.066)
            target=next((t for t in self.state['targets'] if t['wire_id']==identity),None)
            if target is None:break
        else:self.fail('normal melee did not finish hunt')
        drop=next(c for c in self.state['corpses'] if c['spawn_key']==key and c['generation']==generation)
        self.pose(drop['x'],drop['y'])
        item=dict(wire_id=drop['loot_wire_id'],definition_id=drop_definition if drop_definition is not None else (135 if key.startswith('K07') else 2033),quantity=1)
        self.packet(struct.pack('<II',0x32c,drop['wire_id']))
        self.packet(pickup(item,drop['wire_id']));self.packet(place(item,0,0,1))
        self.assertIn(item['wire_id'],[i['wire_id'] for i in self.state['character']['items']])

    def test_training_dagger_normal_lizards_leather_sale_supply_growth_and_reload(self):
        self.exercise_progression()

    def test_earned_sword_five_purchase_normal_lizards_supply_and_reload(self):
        self.exercise_progression(58)

    def exercise_progression(self,weapon_definition=50):
        # Only position/time are simulated: no HP, XP, gold, item or kill injection.
        with self.running():
            self.assertEqual(self.state['character']['gold'],0)
            self.ok('command',text='talk instructor');self.ok('command',text='quest accept')
            for generation in range(1,6):
                self.rest(3744,3696);self.tick(8.01);self.hunt('K07/fowl/01')
                if generation==3:
                    self.ok('command',text='home');self.packet(READY)
                    self.ok('command',text='talk instructor');self.ok('command',text='quest turnin')
                    self.ok('command',text='quest dagger')
                    c=self.state['character'];weapon=next(i for i in c['items'] if i['definition_id']==50)
                    self.packet(pickup(weapon,c['object_id']));self.packet(place(weapon,1,16,1))
            self.assertEqual(self.state['character']['gold'],750)
            weapon_cost=0
            if weapon_definition==58:
                from arcane.skill_rules import EXPERIENCE
                for _ in range(100):
                    if self.state['character']['knowledge_xp'][18]>=EXPERIENCE[5]:break
                    self.rest(3744,3696);self.tick(8.01);self.hunt('K07/fowl/01')
                self.assertGreaterEqual(self.state['character']['knowledge_xp'][18],EXPERIENCE[5])
                self.ok('command',text='travel m07');self.packet(READY)
                self.ok('command',text='tp 6323 6935');self.packet(READY)
                merchant=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='M07/yahya'")[0][0]
                self.packet(target_action(2,merchant))
                self.packet(body_request('쇼트 소드 구입 (115골드, 힘10/검술5)'))
                self.packet(intent_request(self.state['native']['intent']['token']))
                self.packet(struct.pack('<I',0x383))
                c=self.state['character'];dagger=next(i for i in c['items'] if i['definition_id']==50)
                self.packet(pickup(dagger,c['object_id']));self.packet(place(dagger,0,0,3))
                sword=next(i for i in self.state['character']['items'] if i['definition_id']==58)
                self.packet(pickup(sword,c['object_id']));self.packet(place(sword,1,16,1))
                self.assertEqual(next(i for i in self.state['character']['items'] if i['definition_id']==58)['container'],1)
                weapon_cost=115
                self.assertEqual(self.state['character']['gold'],750-weapon_cost)
            before_xp=self.state['character']['knowledge_xp'][18]
            spent=0
            for hunt_index in range(5):
                self.ok('command',text='travel i08');self.packet(READY)
                self.rest(3120,2896);self.tick(30.01);self.hunt('I08/lizard/01')
                if hunt_index<4:
                    self.ok('command',text='home');self.packet(READY)
                    self.npc=self.npcs['K07/pharmacist']
                    self.ok('command',text=f"tp {self.npc['x']} {self.npc['y']}");self.packet(READY)
                    quantity=5-sum(i['quantity'] for i in self.state['character']['items'] if i['definition_id']==191)
                    if quantity:
                        q,_=potions.MagicPotionShopTests.offer(self)
                        potions.MagicPotionShopTests.purchase(self,q,definition=191,quantity=quantity);self.ack()
                        spent+=25*quantity
            self.assertEqual(sum(i['definition_id']==2033 for i in self.state['character']['items']),5)
            self.assertGreater(self.state['character']['knowledge_xp'][18],before_xp)
            self.npc=self.npcs['K07/general_store'];self.to_james()
            for _ in range(5):
                q,_=self.offer();self.packet(self.request_sale(q,2033));self.ack()
            self.assertEqual(self.state['character']['gold'],815-weapon_cost-spent)
            self.npc=self.npcs['K07/pharmacist']
            self.ok('command',text=f"tp {self.npc['x']} {self.npc['y']}");self.packet(READY)
            for definition in (191,193):
                q,_=potions.MagicPotionShopTests.offer(self)
                potions.MagicPotionShopTests.purchase(self,q,definition=definition);self.ack()
            self.assertEqual(self.state['character']['gold'],755-weapon_cost-spent)
            self.assertEqual(self.sql("SELECT definition_id,unit_price FROM trade_receipts WHERE verb='sell' ORDER BY rowid"),[(2033,13)]*5)
            self.assertEqual(self.sql('SELECT gold FROM characters'),[(750+self.sql('SELECT sum(gold_delta) FROM trade_receipts')[0][0],)])
            print(f'Regional progression: weapon={weapon_definition}; 5 full-HP lizards; weapon cost={weapon_cost}; supply spent={spent+60}; final gold={755-weapon_cost-spent}')
            saved=(self.state['character']['knowledge_xp'],self.state['character']['base_points'])
        with self.running():
            self.assertEqual(self.state['character']['gold'],755-weapon_cost-spent)
            self.assertEqual((self.state['character']['knowledge_xp'],self.state['character']['base_points']),saved)


class RegionalTcpTests(unittest.TestCase):
    setUpClass=classmethod(tcp.RustServerTests.setUpClass.__func__)
    setUp=tcp.RustServerTests.setUp
    server=tcp.RustServerTests.server
    exchange=tcp.RustServerTests.exchange
    enter=tcp.RustServerTests.enter
    sql=RegionalWorldTests.sql
    snapshot=RegionalWorldTests.snapshot

    @contextmanager
    def connected(self):
        with socket.create_connection(self.address,timeout=3) as sock:
            tcp.receive(sock);sock.sendall(tcp.LOGIN)
            selection=tcp.receive(sock)
            self.assertEqual(struct.unpack_from('<IH',selection,5),(0x1201,5))
            yield sock
            sock.shutdown(socket.SHUT_WR)
            while sock.recv(65536):pass

    def lost_reply(self,sock,request,committed):
        for byte in frame(b'#',request):sock.sendall(bytes([byte]))
        deadline=time.monotonic()+4
        while not committed() and time.monotonic()<deadline:time.sleep(.02)
        self.assertTrue(committed(),'request did not commit before response was read')

    def sale_offer(self,sock,npc):
        self.exchange(sock,target_action(2,npc,2683,4317),body_request('전리품 판매'))
        replies=self.exchange(sock,struct.pack('<II',0x32c,npc),fragmented=True)
        quote=next(r for r in replies if r[5:9]==b'SHOP')
        return struct.unpack_from('<I',quote,5+28)[0]

    def test_default_migration_hunt_unread_loot_sale_reconnect_restart_and_rollback_client(self):
        self.store.claim_grant(self.character['id'])
        self.sql("UPDATE characters SET map='I08',x=4624,y=3792")
        with self.server(level=10):
            self.assertTrue(self.ready['client_features']['regional'])
            self.assertEqual(self.ready['startup']['migration']['to_version'],17)
            with self.connected() as sock:self.enter(sock)
            self.assertEqual(self.sql("SELECT count(*) FROM encounters WHERE map='I08'"),[(5,)])
            target=self.sql("SELECT wire_id FROM encounters WHERE spawn_key='I08/lizard/01'")[0][0]
            # Boundary fixture; ordinary full-HP hunting is tested above.
            self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(target,))
            with self.connected() as sock:
                self.enter(sock)
                attack=target_action(1,target,4624,3792)
                self.exchange(sock,attack,fragmented=True)
                corpse,loot=self.sql('SELECT wire_id,loot_wire_id FROM corpses WHERE wire_id=?',(target,))[0]
                item=dict(wire_id=loot,definition_id=2033,quantity=1)
                self.exchange(sock,struct.pack('<II',0x32c,corpse),pickup(item,corpse),fragmented=True)
                take=place(item,0,0,1)
                self.lost_reply(sock,take,lambda:self.sql('SELECT count(*) FROM items WHERE wire_id=?',(loot,))==[(1,)])
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,attack,take,fragmented=True)
                self.assertEqual(self.sql('SELECT kills,experience FROM characters'),[(1,38)])
                self.exchange(sock,tcp.chat('home'),READY)
                self.exchange(sock,tcp.chat('tp 2683 4317'),READY)
                npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/general_store'")[0][0]
                epoch=self.sale_offer(sock,npc)
                sell=economy.sell_wire(loot,epoch,npc,definition=2033)
                self.lost_reply(sock,sell,lambda:self.sql('SELECT gold FROM characters')==[(13,)])
            committed=self.snapshot()
        with self.server(level=10):
            self.assertEqual(self.ready['startup']['migration']['from_version'],17)
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,sell,take,fragmented=True)
                self.assertEqual(self.snapshot(),committed)
                self.exchange(sock,tcp.chat('travel i09'),READY)
                self.assertEqual(self.sql("SELECT count(*) FROM encounters WHERE map='I09'"),[(3,)])
        with self.server(level=9):
            self.assertNotIn('regional',self.ready['client_features'])
            self.assertEqual(self.ready['startup']['migration']['to_version'],17)
            with self.connected() as sock:
                frames=self.enter(sock)
                snakes=self.sql("SELECT wire_id FROM encounters WHERE map='I09'")
                for identity, in snakes:self.assertNotIn(struct.pack('<IBH',identity,2,6),b''.join(frames))
            self.assertEqual(self.sql('SELECT definition_id,unit_price,gold_delta FROM trade_receipts'),[(2033,13,13)])

    def test_sale_sql_failure_disconnects_without_mutation_and_retry_commits_once(self):
        self.store.claim_grant(self.character['id'])
        self.sql("UPDATE characters SET x=2683,y=4317")
        with self.server(level=10):
            self.sql('INSERT INTO items VALUES(110000777,1,2033,1,0,2,0,NULL)')
            with self.connected() as sock:
                self.enter(sock)
                npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/general_store'")[0][0]
                epoch=self.sale_offer(sock,npc)
                request=economy.sell_wire(110000777,epoch,npc,definition=2033)
                self.sql("CREATE TRIGGER fail_sale BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'sale'); END")
                before=self.snapshot();sock.sendall(frame(b'#',request))
                self.assertEqual(sock.recv(1),b'');self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_sale')
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,request)
                self.assertEqual(self.sql('SELECT gold FROM characters'),[(0,)])
                epoch=self.sale_offer(sock,npc)
                retry=economy.sell_wire(110000777,epoch,npc,definition=2033)
                self.exchange(sock,retry,retry,fragmented=True)
                self.assertEqual(self.sql('SELECT gold FROM characters'),[(13,)])
                self.assertEqual(self.sql('SELECT count(*) FROM trade_receipts'),[(1,)])


if __name__=='__main__':unittest.main()
