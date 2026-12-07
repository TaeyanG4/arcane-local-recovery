"""Version 1.3.0: frontier migration, combat and trophy transactions; temp saves."""
from contextlib import closing, contextmanager
import hashlib
import sqlite3
import struct
import subprocess
import unittest

import test_regional_hunting as regional
import test_rust_migration as migration
import test_dungeon_campaign as campaign
import test_fireball as fireball
import test_loot_economy as economy
from test_frontier_native import FrontierHarness
from test_rust_world import READY, pickup, place
import test_rust_server as tcp
from test_local_world import target_action
from arcane.arcane_protocol import FrameReader, frame

FLAGS=(*economy.FLAGS,'--regional-hunt','--frontier-hunt')
MAPS=('K08','L11')
SPECIES=((153,2035,41,12,18),(196,2061,35,8,15))


class FrontierMigrationTests(unittest.TestCase):
    setUpClass=regional.RegionalMigrationTests.__dict__['setUpClass']
    setUp=regional.RegionalMigrationTests.setUp
    seed=regional.RegionalMigrationTests.seed
    run_command=regional.RegionalMigrationTests.run_command
    check_backup=regional.RegionalMigrationTests.check_backup
    store=regional.RegionalMigrationTests.store
    filled=regional.RegionalMigrationTests.filled

    def test_old_versions_empty_creation_backup_and_no_downgrade(self):
        upgrades={12:'nutrition',13:'regional',19:'debuff',23:'mobility'}
        for version in (0,1,7,12,13,19,23):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3'
                if version:
                    self.seed(min(version,7))
                    if version in upgrades:self.run_command('migrate-'+upgrades[version]+'-store')
                before=migration.snapshot(self.path,schema=True) if version else None
                result=self.run_command('migrate-frontier-store')
                self.assertEqual((result['from_version'],result['to_version']),(version,24))
                if before:self.check_backup(result['backup'],before)
                else:self.assertIsNone(result['backup'])
                after=migration.snapshot(self.path,schema=True)
                if version==23:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
                for command in ('migrate-frontier-store','migrate-mobility-store','migrate-store'):
                    self.assertIsNone(self.run_command(command)['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_all_child_rows_effects_and_ids_survive_rebuild(self):
        self.filled();self.run_command('migrate-mobility-store')
        with closing(sqlite3.connect(self.path)) as db:
            for ability,duration in ((1020,180000),(1021,30000),(1044,30000),(1046,30000),(1270,30000),(1271,120000),(1272,30000),(1273,120000)):
                db.execute("INSERT INTO ability_effects VALUES(1,?,2,'ACTIVE',1000,?,1001)",(ability,1000+duration))
            db.commit()
        before=migration.snapshot(self.path,schema=True)
        result=self.run_command('migrate-frontier-store');self.check_backup(result['backup'],before)
        after=migration.snapshot(self.path,schema=True)
        for key in before:
            if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            for kind in (150,153,161,162,181,196,201,205,209):db.execute('UPDATE corpses SET definition_id=?',(kind,))
            for kind in (135,2031,2033,2035,2054,2061):db.execute('UPDATE kill_claims SET drop_definition=?',(kind,))
            for sql in ('UPDATE corpses SET definition_id=169','UPDATE corpses SET definition_id=167',
                        'UPDATE kill_claims SET drop_definition=2030','UPDATE kill_claims SET drop_quantity=2'):
                with self.assertRaises(sqlite3.IntegrityError):db.execute(sql)
            db.rollback()

    def test_custom_tables_and_ddl_failure_are_atomic(self):
        cases=['CREATE TABLE kill_claims_v13(blocked INTEGER)','PRAGMA user_version=24']
        for table in ('corpses','kill_claims','medicine_loot'):
            cases += [f'CREATE INDEX custom_index ON {table}(owner_id)',
                      f'ALTER TABLE {table} ADD COLUMN custom INTEGER',
                      f'CREATE TRIGGER custom_trigger AFTER DELETE ON {table} BEGIN SELECT 1; END']
        for index,sql in enumerate(cases):
            with self.subTest(sql=sql):
                self.path=self.root/str(index)/'save.sqlite3';self.filled();self.run_command('migrate-mobility-store')
                with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
                before=migration.snapshot(self.path,schema=True);raw=hashlib.sha256(self.path.read_bytes()).hexdigest()
                self.run_command('migrate-frontier-store',success=False)
                self.assertEqual(migration.snapshot(self.path,schema=True),before)
                self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),raw)


class FrontierWorldTests(unittest.TestCase):
    setUpClass=regional.RegionalWorldTests.__dict__['setUpClass']
    store=regional.RegionalWorldTests.store
    sql=regional.RegionalWorldTests.sql
    snapshot=regional.RegionalWorldTests.snapshot
    ok=regional.RegionalWorldTests.ok
    packet=regional.RegionalWorldTests.packet
    tick=regional.RegionalWorldTests.tick
    pose=regional.RegionalWorldTests.pose
    brain=regional.RegionalWorldTests.brain
    target_state=regional.RegionalWorldTests.target_state
    corpse=regional.RegionalWorldTests.corpse
    take=regional.RegionalWorldTests.take

    def setUp(self):
        fireball.FireballTests.setUp(self)
        p=subprocess.run([str(campaign.SERVER),'migrate-frontier-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode,0,p.stderr)
        self.rows=[]
        for name in MAPS:self.rows+=self.store(dict(op='ensure_encounters',owner=1,map=name))[0]['ok']

    def choose(self,kind,map_name='K08',hp=None):
        regional.RegionalWorldTests.choose(self,kind,map_name,hp)

    @contextmanager
    def running(self,flags=FLAGS):
        with fireball.FireballTests.running(self,flags):yield

    def test_population_stability_and_custom_placement_refused(self):
        self.assertEqual(sorted(r['definition_id'] for r in self.rows),[153]*4+[196]*4)
        self.assertEqual([r['max_hp'] for r in self.rows],[240]*8)
        for name in MAPS:
            self.assertEqual(self.store(dict(op='ensure_encounters',owner=1,map=name))[0]['ok'],
                [r for r in self.rows if r['map']==name])
        self.sql("DELETE FROM encounters WHERE spawn_key='K08/orc/01'")
        before=self.snapshot();self.assertIn('error',self.store(dict(op='ensure_encounters',owner=1,map='K08'))[0])
        self.assertEqual(self.snapshot(),before)
        self.sql("UPDATE encounters SET x=x+32 WHERE spawn_key='L11/goblin/01'")
        before=self.snapshot();self.assertIn('error',self.store(dict(op='ensure_encounters',owner=1,map='L11'))[0])
        self.assertEqual(self.snapshot(),before)

    def test_old_mode_hides_frontier_and_cannot_seed_schema23(self):
        self.choose(153)
        with self.running(regional.FLAGS):
            self.assertEqual(self.state['targets'],[]);self.assertEqual(self.state['corpses'],[])
        from arcane.character_store import CharacterStore
        from test_rust_store import APPEARANCE
        self.path=self.path.with_name('old.sqlite3');CharacterStore(self.path).create(0,'이전버전',APPEARANCE)
        p=subprocess.run([str(campaign.SERVER),'migrate-mobility-store','--save',str(self.path)],capture_output=True,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        before=self.snapshot();self.assertIn('error',self.store(dict(op='ensure_encounters',owner=1,map='K08'))[0])
        self.assertEqual(self.snapshot(),before)

    def test_both_trophies_manual_loot_failure_disconnect_and_respawn(self):
        for (kind,drop,xp,_,_),name in zip(SPECIES,MAPS):
            with self.subTest(kind=kind):
                self.choose(kind,name,hp=1)
                with self.running():
                    experience=self.state['character']['experience']
                    self.sql("CREATE TRIGGER fail_frontier BEFORE INSERT ON corpses BEGIN SELECT RAISE(ABORT,'corpse'); END")
                    before=self.snapshot();self.assertIn('error',self.request('attack',target=self.target['wire_id']))
                    self.assertEqual(self.snapshot(),before);self.sql('DROP TRIGGER fail_frontier')
                    self.ok('attack',target=self.target['wire_id'])
                    self.assertEqual(self.state['character']['experience'],experience+xp)
                    corpse_id,loot_id=self.corpse()
                    self.packet(struct.pack('<II',0x32c,corpse_id))
                    self.packet(pickup(dict(wire_id=loot_id,definition_id=drop,quantity=1),corpse_id))
                    self.assertIsNotNone(self.state['held_item'])
                    self.assertEqual(self.sql('SELECT count(*) FROM items WHERE definition_id=?',(drop,)),[(0,)])
                with self.running():
                    self.assertIsNone(self.state['held_item']);self.assertEqual(self.corpse(),(corpse_id,loot_id))
                    self.sql(f"CREATE TRIGGER fail_loot BEFORE INSERT ON items WHEN NEW.definition_id={drop} BEGIN SELECT RAISE(ABORT,'loot'); END")
                    before=self.snapshot();self.take(drop,quick=True);self.assertEqual(self.snapshot(),before)
                    self.sql('DROP TRIGGER fail_loot');self.assertEqual(self.take(drop,quick=True),loot_id)
                    self.tick(30.1)
                    revived=self.sql('SELECT wire_id,hp,generation FROM encounters WHERE spawn_key=?',(self.target['spawn_key'],))[0]
                    self.assertNotEqual(revived[0],self.target['wire_id']);self.assertEqual(revived[1:],(240,2))
                    self.ok('attack',target=self.target['wire_id'])
                    self.assertEqual(self.state['character']['experience'],experience+xp)

    def test_chase_damage_home_return_and_safe_entries(self):
        for (kind,_,_,damage,_),name in zip(SPECIES,MAPS):
            self.choose(kind,name);x,y=self.target['x'],self.target['y']
            # L11's eastern cell is a verified static obstacle; approach from clear west.
            self.sql('UPDATE characters SET x=?,hp=60',(x-80,))
            with self.running():
                self.tick(0);hp=self.state['character']['hp'];moved=False
                for _ in range(100):
                    self.tick(.066);live=self.target_state();moved|=(live['x'],live['y'])!=(x,y)
                    if self.state['character']['hp']<hp:break
                self.assertTrue(moved,(kind,name,self.brain()));self.assertEqual(hp-self.state['character']['hp'],damage)
                self.pose(x-700,y)
                for _ in range(120):self.tick(.1)
                self.assertEqual(self.brain()['mode'],'idle')
                self.assertEqual((self.target_state()['x'],self.target_state()['y']),(x,y))
        for name,x,y in (('K08',4144,2992),('L11',4080,3856)):
            self.sql('UPDATE characters SET map=?,x=?,y=?,hp=60',(name,x,y))
            with self.running():
                for _ in range(30):self.tick(.1)
                self.assertEqual(self.state['character']['hp'],60)
                self.assertTrue(all(b['mode']=='idle' for b in self.state['monsters'].values()))


class FrontierEconomyTests(unittest.TestCase):
    setUpClass=FrontierWorldTests.__dict__['setUpClass']
    store=FrontierWorldTests.store
    sql=FrontierWorldTests.sql
    snapshot=FrontierWorldTests.snapshot
    ok=FrontierWorldTests.ok
    packet=FrontierWorldTests.packet
    tick=FrontierWorldTests.tick
    choose=FrontierWorldTests.choose
    corpse=FrontierWorldTests.corpse
    take=FrontierWorldTests.take
    running=FrontierWorldTests.running
    offer=economy.LootEconomyTests.offer
    request_sale=economy.LootEconomyTests.request_sale
    ack=economy.LootEconomyTests.ack
    to_james=regional.RegionalEconomyTests.to_james

    def setUp(self):
        FrontierWorldTests.setUp(self)
        rows=self.store(dict(op='npcs',owner=1,map='K07'))[0]['ok']
        self.npcs={r['npc_key']:r for r in rows};self.npc=self.npcs['K07/general_store']

    def test_native_sale_atomic_failure_replay_and_reconnect(self):
        for (kind,drop,_,_,price),name in zip(SPECIES,MAPS):
            with self.subTest(kind=kind):
                self.choose(kind,name,hp=1)
                with self.running():
                    self.ok('attack',target=self.target['wire_id']);item=self.take(drop)
                    self.to_james();q,reply=self.offer();gold=self.state['character']['gold']
                    h=FrontierHarness(drop);h.c.put(h.loot+0x48,item);h.c.call(0x4c2b00,0x58dd1c,[h.loot])
                    h.identity(self.state['character']['object_id'],self.npc['wire_id'])
                    h.wallet(gold,q['revision']);h.open_sale()
                    for raw in reply['frames']:h.feed(bytes.fromhex(raw))
                    h.select();h.confirm();request=h.requests[-1]
                    self.assertEqual(request,self.request_sale(q,drop))
                    self.sql("CREATE TRIGGER fail_sale BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'sale'); END")
                    before=self.snapshot();self.assertIn('error',self.request('packet',hex=request.hex()));self.assertEqual(self.snapshot(),before)
                    self.sql('DROP TRIGGER fail_sale')
                with self.running():
                    self.to_james();q,reply=self.offer();request=self.request_sale(q,drop)
                    self.packet(request)
                    self.assertEqual(self.state['character']['gold'],gold+price)
                    before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
                with self.running():
                    self.assertEqual(self.state['character']['gold'],gold+price)
                    self.assertFalse(any(i['definition_id']==drop for i in self.state['character']['items']))
                self.assertEqual(self.sql('SELECT definition_id,unit_price,gold_delta FROM trade_receipts WHERE definition_id=?',(drop,)),[(drop,price,price)])



class FrontierTcpTests(unittest.TestCase):
    setUpClass=regional.RegionalTcpTests.__dict__['setUpClass']
    setUp=regional.RegionalTcpTests.setUp
    server=regional.RegionalTcpTests.server
    exchange=regional.RegionalTcpTests.exchange
    enter=regional.RegionalTcpTests.enter
    sql=regional.RegionalTcpTests.sql
    snapshot=regional.RegionalTcpTests.snapshot
    connected=regional.RegionalTcpTests.connected
    lost_reply=regional.RegionalTcpTests.lost_reply
    sale_offer=regional.RegionalTcpTests.sale_offer

    def roundtrip(self,kind,drop,xp,price,map_name,spawn,xy,*,level=13,previous=12,version=25,population=4):
        self.store.claim_grant(self.character['id'])
        self.sql('UPDATE characters SET map=?,x=?,y=?',(map_name,*xy))
        with self.server(level=level):
            self.assertTrue(self.ready['client_features']['casters' if level==15 else 'infected' if level==14 else 'frontier'])
            self.assertEqual(self.ready['startup']['migration']['to_version'],version)
            with self.connected() as sock:self.enter(sock)
            self.assertEqual(self.sql('SELECT count(*) FROM encounters WHERE map=?',(map_name,)),[(population,)])
            target=self.sql('SELECT wire_id FROM encounters WHERE spawn_key=?',(spawn,))[0][0]
            self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(target,))
            with self.connected() as sock:
                self.enter(sock);attack=target_action(1,target,*xy)
                self.exchange(sock,attack,fragmented=True)
                corpse,loot=self.sql('SELECT wire_id,loot_wire_id FROM corpses WHERE wire_id=?',(target,))[0]
                item=dict(wire_id=loot,definition_id=drop,quantity=1)
                self.exchange(sock,struct.pack('<II',0x32c,corpse),pickup(item,corpse),fragmented=True)
                take=place(item,0,0,1)
                self.lost_reply(sock,take,lambda:self.sql('SELECT count(*) FROM items WHERE wire_id=?',(loot,))==[(1,)])
        # An old executable opens schema24 without downgrading or discarding
        # trophies. Its world omits frontier actors and corpses.
        with self.server(level=previous):
            self.assertNotIn('casters' if level==15 else 'infected' if level==14 else 'frontier',self.ready['client_features'])
            self.assertEqual(self.ready['startup']['migration']['to_version'],version)
            with self.connected() as sock:
                frames=self.enter(sock)
                self.assertNotIn(struct.pack('<I',target),b''.join(frames))
            self.assertEqual(self.sql('SELECT definition_id,quantity FROM items WHERE wire_id=?',(loot,)),[(drop,1)])
        with self.server(level=level):
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,attack,take,fragmented=True)
                self.assertEqual(self.sql('SELECT kills,experience FROM characters'),[(1,xp)])
                self.exchange(sock,tcp.chat('home'),READY)
                self.exchange(sock,tcp.chat('tp 2683 4317'),READY)
                npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/general_store'")[0][0]
                epoch=self.sale_offer(sock,npc)
                request=economy.sell_wire(loot,epoch,npc,definition=drop)
                self.sql("CREATE TRIGGER fail_tcp_sale BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'sale'); END")
                before=self.snapshot();sock.sendall(frame(b'#',request))
                self.assertEqual(sock.recv(1),b'');self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_tcp_sale')
            with self.connected() as sock:
                self.enter(sock);epoch=self.sale_offer(sock,npc)
                sell=economy.sell_wire(loot,epoch,npc,definition=drop)
                self.lost_reply(sock,sell,lambda:self.sql('SELECT gold FROM characters')==[(price,)])
            committed=self.snapshot()
        with self.server(level=level):
            self.assertEqual(self.ready['startup']['migration']['from_version'],version)
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,sell,take,fragmented=True)
                self.assertEqual(self.snapshot(),committed)
            self.assertEqual(self.sql('SELECT definition_id,unit_price,gold_delta FROM trade_receipts'),[(drop,price,price)])

    def test_orc_loot_sale_lost_reply_restart_and_previous_client(self):
        self.roundtrip(153,2035,41,18,'K08','K08/orc/01',(4784,2992))

    def test_goblin_loot_sale_lost_reply_restart_and_previous_client(self):
        self.roundtrip(196,2061,35,15,'L11','L11/goblin/01',(3280,4176))


class FrontierProgressionTests(unittest.TestCase):
    setUpClass=FrontierWorldTests.__dict__['setUpClass']
    setUp=FrontierEconomyTests.setUp
    sql=FrontierWorldTests.sql
    store=FrontierWorldTests.store
    ok=FrontierWorldTests.ok
    packet=FrontierWorldTests.packet
    tick=FrontierWorldTests.tick
    running=FrontierWorldTests.running
    pose=FrontierWorldTests.pose
    to_james=FrontierEconomyTests.to_james
    offer=FrontierEconomyTests.offer
    request_sale=FrontierEconomyTests.request_sale
    ack=FrontierEconomyTests.ack
    use=regional.RegionalProgressionTests.use
    rest=regional.RegionalProgressionTests.rest

    def hunt(self,key):
        drop=2035 if '/orc/' in key else 2061 if '/goblin/' in key else None
        regional.RegionalProgressionTests.hunt(self,key,drop)

    def test_earned_sword_regional_supplies_and_full_health_frontier_hunts(self):
        # Existing real-cost progression earns the training reward and Sword5,
        # buys/equips a short sword, hunts five full-HP lizards and buys supplies.
        # Only positions and simulated clock advance; no HP/XP/gold/kill grants.
        regional.RegionalProgressionTests.exercise_progression(self,58)
        import test_magic_potion as potions
        with self.running():
            before_xp=self.state['character']['knowledge_xp'][18]
            for map_name,key,drop,price,entry in (
                ('K08','K08/orc/01',2035,18,(4144,2992)),
                ('L11','L11/goblin/01',2061,15,(4080,3856))):
                self.ok('command',text='home');self.packet(READY)
                self.npc=self.npcs['K07/pharmacist']
                self.ok('command',text=f"tp {self.npc['x']} {self.npc['y']}");self.packet(READY)
                quantity=5-sum(i['quantity'] for i in self.state['character']['items'] if i['definition_id']==191)
                if quantity:
                    q,_=potions.MagicPotionShopTests.offer(self)
                    potions.MagicPotionShopTests.purchase(self,q,definition=191,quantity=quantity);self.ack()
                self.ok('command',text='travel '+map_name.lower());self.packet(READY)
                self.rest(*entry)
                target=next(t for t in self.state['targets'] if t['spawn_key']==key)
                self.assertEqual((target['hp'],target['max_hp']),(240,240))
                self.hunt(key)
                self.npc=self.npcs['K07/general_store'];self.to_james()
                gold=self.state['character']['gold'];q,_=self.offer()
                self.packet(self.request_sale(q,drop));self.ack()
                self.assertEqual(self.state['character']['gold'],gold+price)
            self.assertGreater(self.state['character']['knowledge_xp'][18],before_xp)
            self.assertEqual(self.sql("SELECT definition_id,unit_price FROM trade_receipts WHERE definition_id IN(2035,2061)"),[(2035,18),(2061,15)])
            saved=(self.state['character']['gold'],self.state['character']['knowledge_xp'],self.state['character']['base_points'])
            print('Frontier progression: earned Sword5 and short sword; five lizards; full-HP Orc/Goblin; supplies and trophy sales; final gold='+str(saved[0]))
        with self.running():
            self.assertEqual((self.state['character']['gold'],self.state['character']['knowledge_xp'],self.state['character']['base_points']),saved)

if __name__=='__main__':unittest.main()
