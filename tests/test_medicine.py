"""Version 1.1.0: Medicine contracts include restored disease/poison cures.

Uses original x86 in isolated memory and a bounded diagnostic subprocess.
Only disposable saves are used. No game GUI or actual character save is opened.
"""
import json
from pathlib import Path
import struct
import sys
import unittest
from contextlib import closing
import sqlite3
import subprocess
import socket
import time

import test_rust_compat as compatibility

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
from probe_skill_integration import medicine_probe,prepared,base_points
from native_codec import NativeCodec
import test_native_protocol as protocol
from arcane.world_protocol import event
from arcane.skill_rules import EXPERIENCE, POINTS
import test_rust_migration as migration
import test_dungeon_campaign as campaign
import test_fireball as fireball
import test_rust_server as tcp
from test_cat_soul import cat_action
from test_local_world import move_action
from test_rust_world import READY, pickup, place

SERVER=ROOT/'arcane/rust/target/debug/arcane-server.exe'


class MedicineMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup

    def test_versions_one_to_ten_preserve_all_rows_with_verified_backup(self):
        for version in range(1,11):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3'
                self.seed(min(version,7))
                if version>=8:
                    self.run_command({8:'migrate-dungeon-store',9:'migrate-campaign-store',10:'migrate-support-store'}[version])
                before=migration.snapshot(self.path,schema=True)
                result=self.run_command('migrate-medicine-store')
                self.assertEqual((result['from_version'],result['to_version']),(version,11))
                self.check_backup(result['backup'],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=7:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(before[key],after[key],key)
                for name in ('medicine_items','medicine_loot','medicine_cooldowns'):
                    self.assertEqual(after[name],[])
                for command in ('migrate-medicine-store','migrate-support-store','migrate-store'):
                    self.assertIsNone(self.run_command(command)['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_rebuild_failure_rolls_back_new_tables_and_keeps_verified_backup(self):
        for index,sql in enumerate((
            'CREATE TABLE medicine_loot(blocked INTEGER)',
            'CREATE TABLE ability_effects_v11(blocked INTEGER)',
            'CREATE INDEX custom_effect ON ability_effects(state)',
        )):
            self.path=self.root/str(index)/'save.sqlite3';self.seed()
            self.run_command('migrate-support-store')
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-medicine-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
            self.assertTrue(any(migration.snapshot(p,schema=True)==before
                for p in (self.path.parent/'backups').glob('*.sqlite3')))

    def test_forged_version_and_corrupt_reference_rejected(self):
        result=self.run_command('migrate-medicine-store')
        self.assertEqual((result['from_version'],result['to_version'],result['backup']),(0,11,None))
        self.path=self.root/'false'/'save.sqlite3';self.seed()
        self.run_command('migrate-support-store')
        with closing(sqlite3.connect(self.path)) as db:db.execute('PRAGMA user_version=11')
        before=migration.snapshot(self.path,schema=True)
        self.run_command('migrate-medicine-store',success=False)
        self.run_command('check-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.path=self.root/'corrupt'/'save.sqlite3';self.seed();self.run_command('migrate-medicine-store')
        with closing(sqlite3.connect(self.path)) as db:
            # FK bypass is deliberate corruption, not a legitimate service path.
            db.execute('INSERT INTO medicine_items VALUES(12345,492,0)');db.commit()
        before=migration.snapshot(self.path,schema=True)
        self.run_command('check-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)


class MedicineStoreTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    store=campaign.CampaignWorldTests.store

    def setUp(self):
        migration.RustMigrationTests.setUp(self)
        self.seed();self.run_command('migrate-medicine-store')
        self.sql("UPDATE characters SET map='K07',x=4208,y=3696,hp=30")

    def sql(self,statement,values=()):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA foreign_keys=ON')
            rows=db.execute(statement,values).fetchall();db.commit();return rows

    def saved(self,slot=0):return self.store(dict(op='get',slot=slot))[0]['ok']
    def snapshot(self):return migration.snapshot(self.path,schema=True)
    def use(self,ability=1200,target=None,now=1000000,owner=1,revision=None):
        r=dict(owner=owner,revision=self.saved(owner-1)['revision'] if revision is None else revision,
               ability=ability,target=target,epoch_ms=now)
        return self.store({'op':'use_medicine','use':r})[0]
    def food(self,item=100000900,slot=2,germ=492,owner=1,container=0):
        self.sql("INSERT INTO items VALUES(?,?,135,1,?,?,0,NULL)",(item,owner,container,slot))
        if germ is not None:self.sql('INSERT INTO medicine_items VALUES(?,?,0)',(item,germ))
        return item
    def level(self,level):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE owner_id=1 AND knowledge_id=11',(EXPERIENCE[level],))

    def test_detection_once_per_item_growth_lifetime_and_native_reload(self):
        item=self.food();self.sql('UPDATE knowledge_progress SET experience=169 WHERE owner_id=1 AND knowledge_id=11')
        before=self.saved();result=self.use()['ok'];saved=result['character']
        self.assertEqual((result['inspected_item'],result['experience_delta'],result['effect_generation'],result['effect_added']),(item,10,1,True))
        self.assertEqual(saved['knowledge_xp'][11],179)
        self.assertNotEqual(saved['base_points'],before['base_points'])
        self.assertEqual(saved['mp'],before['mp'])
        self.assertEqual(saved['effects'][0]['expires_at_epoch_ms'],1060000)
        state=self.snapshot();self.assertIn('error',self.use(now=1001000));self.assertEqual(self.snapshot(),state)
        second=self.food(100000901,3,None);result=self.use(now=1001000)['ok']
        self.assertEqual((result['inspected_item'],result['effect_added']),(second,False))
        self.assertEqual(result['character']['effects'][0]['expires_at_epoch_ms'],1060000)
        # The Rust full actor reaches the original reader/writer with infection
        # and detection intact, independent of the Python actor serializer.
        raw=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],
            input=json.dumps(dict(op='player',character=result['character'],preview=False))+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=15,check=True,
            creationflags=subprocess.CREATE_NO_WINDOW)
        body=bytes.fromhex(json.loads(raw.stdout)['ok']);codec,_=prepared(result['character'],body)
        self.assertEqual(codec.write_actor(),body)
        expired=self.store(dict(op='expire_support',owner=1,revision=self.saved()['revision'],now_ms=1060000,force=[]))[0]['ok']
        self.assertEqual(expired[1],[[1200,1]])
        result=self.use(now=1060000)['ok']
        self.assertEqual((result['effect_generation'],result['experience_delta']),(2,0))

    def test_disinfection_requires_level_bag_ownership_and_changes_in_place(self):
        item=self.food();self.level(10);before=self.snapshot()
        self.assertIn('error',self.use(1201,item));self.assertEqual(self.snapshot(),before)
        self.level(11)
        foreign=self.food(100000901,2,owner=2)
        quick=self.food(100000902,3,container=2)
        clean=self.food(100000903,4,None)
        for target in (foreign,quick,clean,999,1000001):
            before=self.snapshot();self.assertIn('error',self.use(1201,target));self.assertEqual(self.snapshot(),before)
        before=self.saved();result=self.use(1201,item)['ok'];saved=result['character']
        self.assertEqual(result['experience_delta'],10)
        self.assertEqual(result['changed_item']['wire_id'],item)
        self.assertNotIn('germ',result['changed_item'])
        self.assertEqual(len(saved['items']),len(before['items']))
        self.assertEqual(self.sql('SELECT germ_definition,examined FROM medicine_items WHERE wire_id=?',(item,)),[(None,0)])
        before=self.snapshot();self.assertIn('error',self.use(1201,item,now=1001000));self.assertEqual(self.snapshot(),before)

    def test_three_original_effects_round_trip_and_expire_independently(self):
        self.food();self.use()
        self.sql('UPDATE knowledge_progress SET experience=? WHERE owner_id=1 AND knowledge_id=14',(EXPERIENCE[21],))
        self.sql('UPDATE characters SET mp=51 WHERE id=1')
        for ability in (1270,1272):
            self.assertIn('ok',self.store(dict(op='cast_soul',owner=1,revision=self.saved()['revision'],now_ms=1001000,ability=ability))[0])
        saved=self.saved();self.assertEqual([e['ability_id'] for e in saved['effects']],[1200,1270,1272])
        raw=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],
            input=json.dumps(dict(op='player',character=saved,preview=False))+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=15,check=True,
            creationflags=subprocess.CREATE_NO_WINDOW)
        body=bytes.fromhex(json.loads(raw.stdout)['ok']);codec,_=prepared(saved,body)
        self.assertEqual(codec.write_actor(),body)
        self.assertEqual(codec.call(0x4831a0,codec.actor),saved['base_levels'][0]+10)
        expired=self.store(dict(op='expire_support',owner=1,revision=saved['revision'],now_ms=1031000,force=[]))[0]['ok']
        self.assertEqual(expired[1],[[1270,1],[1272,1]])
        self.assertEqual([e['ability_id'] for e in expired[0]['effects']],[1200])

    def test_first_aid_self_missing_hp_requirement_cooldown_and_clock(self):
        self.level(20);before=self.snapshot()
        self.assertIn('error',self.use(1202,1000001));self.assertEqual(self.snapshot(),before)
        self.level(21);before=self.snapshot()
        for target in (None,1,1000002,100000900):
            self.assertIn('error',self.use(1202,target));self.assertEqual(self.snapshot(),before)
        saved=self.saved();maximum=max(30,saved['base_levels'][3]*4)
        result=self.use(1202,1000001)['ok']
        self.assertEqual(result['healed'],min(maximum-30,(maximum+9)//10))
        self.assertEqual(result['character']['knowledge_xp'][11],EXPERIENCE[21]+3)
        before=self.snapshot()
        for now in (999999,1000000,1009999):
            self.assertIn('error',self.use(1202,1000001,now));self.assertEqual(self.snapshot(),before)
        self.assertIn('ok',self.use(1202,1000001,1010000))
        self.sql('UPDATE characters SET hp=? WHERE id=1',(maximum,));before=self.snapshot()
        self.assertIn('error',self.use(1202,1000001,1020000));self.assertEqual(self.snapshot(),before)

    def test_last_write_failure_rolls_back_infection_hp_growth_and_cooldowns(self):
        item=self.food();self.level(21)
        self.sql("CREATE TRIGGER fail_med BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'last write'); END")
        for ability,target in ((1200,None),(1201,item),(1202,1000001)):
            before=self.snapshot();self.assertIn('error',self.use(ability,target));self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_med');prior=self.saved()['revision'];self.use(1201,item)
        before=self.snapshot();self.assertIn('error',self.use(1202,1000001,revision=prior));self.assertEqual(self.snapshot(),before)

    def test_infection_claim_kill_loot_rollback_reconnect_move_and_deletion(self):
        targets=self.store(dict(op='ensure_encounters',owner=1,map='K07'))[0]['ok']
        target=next(t for t in targets if t['definition_id']==205)
        self.sql('UPDATE characters SET x=?,y=?,hp=30 WHERE id=1',(target['x'],target['y']))
        self.sql('UPDATE encounters SET generation=3,hp=1 WHERE wire_id=?',(target['wire_id'],))
        def attack():return self.store(dict(op='attack',owner=1,revision=self.saved()['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=1000000))[0]
        self.sql("CREATE TRIGGER fail_infect BEFORE INSERT ON medicine_loot BEGIN SELECT RAISE(ABORT,'infection'); END")
        before=self.snapshot();self.assertIn('error',attack());self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_infect');self.assertIn('ok',attack())
        corpse=self.store(dict(op='corpses',owner=1,map='K07',epoch_ms=1000001))[0]['ok'][0]
        self.assertEqual(corpse['germ'],492)
        loot=dict(owner=1,revision=self.saved()['revision'],corpse_id=corpse['wire_id'],wire_id=corpse['loot_wire_id'],destination=0,slot=0,epoch_ms=1000001)
        self.sql("CREATE TRIGGER fail_transfer BEFORE INSERT ON medicine_items BEGIN SELECT RAISE(ABORT,'transfer'); END")
        before=self.snapshot();self.assertIn('error',self.store(dict(op='take_loot',loot=loot))[0]);self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_transfer');saved=self.store(dict(op='take_loot',loot=loot))[0]['ok']
        item=next(i for i in saved['items'] if i['wire_id']==loot['wire_id']);self.assertEqual(item['germ'],492)
        saved=self.store(dict(op='move',owner=1,revision=saved['revision'],wire_id=item['wire_id'],source=[0,item['slot']],destination=[2,20]))[0]['ok']
        self.assertEqual(next(i for i in self.saved()['items'] if i['wire_id']==item['wire_id'])['germ'],492)
        self.sql('DELETE FROM items WHERE wire_id=?',(item['wire_id'],))
        self.assertEqual(self.sql('SELECT * FROM medicine_items'),[])
        self.assertEqual(self.sql('PRAGMA foreign_key_check'),[])

    def test_cap_plateau_and_invalid_clock_leave_experience_consistent(self):
        self.food();self.level(50)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE owner_id=1 AND knowledge_id=11',(EXPERIENCE[51]-1,))
        before=self.saved();result=self.use()['ok']
        self.assertEqual(result['experience_delta'],0)
        self.assertEqual(result['character']['knowledge_xp'][11],before['knowledge_xp'][11])
        self.assertEqual(result['character']['base_points'],before['base_points'])
        before=self.snapshot();self.assertIn('error',self.use(now=-1));self.assertEqual(self.snapshot(),before)


class MedicineWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    running=fireball.FireballTests.running
    food=MedicineStoreTests.food
    store=campaign.CampaignWorldTests.store

    def setUp(self):
        fireball.FireballTests.setUp(self)
        result=subprocess.run([str(SERVER),'migrate-medicine-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.sql('UPDATE characters SET hp=30')

    def cast(self,ability=1200,target=None,**kwargs):
        args=((7,ability),) if target is None else ((7,ability),(5,target))
        return self.packet(cat_action(args=args,**kwargs))

    def test_hunting_manual_loot_inspection_sale_and_growth_one_to_twenty_one(self):
        """No XP, stats, drops, generations or enemy HP are seeded.

        Time and position reports are simulated; the active Rust AI, damage,
        respawn, corpse drag, Medicine and sale transactions run normally.
        This is progression acceptance, not a real-time or GUI playthrough.
        """
        from test_monster_ai import MonsterWorldTests
        pose=lambda x,y:MonsterWorldTests.pose(self,x,y)
        inspected=disinfected=kills=0
        milestones=[]

        def use(ability=1200,target=None):
            args=((7,ability),) if target is None else ((7,ability),(5,target))
            raw=cat_action(args=args);c=self.state['character']
            self.packet(raw[:4]+struct.pack('<HH',c['x'],c['y'])+raw[8:])

        def sell_food():
            self.ok('command',text='tp 2956 1426 0');self.packet(READY)
            self.ok('command',text='talk olga')
            count=sum(i['definition_id']==135 for i in self.state['character']['items'])
            before=self.state['character']['gold']
            for _ in range(count):
                self.ok('command',text='sell 닭고기')
                quote=self.state['interaction']['quote']
                self.assertIsNotNone(quote)
                self.ok('command',text='sell '+quote['token'])
            self.assertEqual(self.state['character']['gold'],before+count*8)
            self.ok('command',text='home');self.packet(READY)

        for milestone in (11,21):
            with self.running(extra_args=campaign.FLAGS):
                self.assertEqual(self.state['character']['knowledge_xp'][11],
                                 100+inspected*10+disinfected*10)
                while self.state['character']['knowledge_xp'][11]<EXPERIENCE[milestone]:
                    self.assertLess(kills,650,'Medicine progression stopped growing')
                    c=self.state['character']
                    # Ordinary passive recovery between hunts; no heal cheat.
                    for _ in range(100):
                        if c['hp']>=max(30,c['base_levels'][3]*4):break
                        self.tick(10.01);c=self.state['character']
                    else:self.fail('safe recovery did not finish')
                    self.tick(8.01)
                    target=next(t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01')
                    self.assertEqual(target['hp'],target['max_hp'])
                    for _ in range(100):
                        pose(target['x']-32,target['y'])
                        self.ok('attack',target=target['wire_id']);self.tick(.76)
                        target=next((t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01'),None)
                        self.assertGreater(self.state['character']['hp'],0)
                        if target is None:break
                    else:self.fail('normal melee could not finish chicken')
                    kills+=1
                    drop=next(c for c in self.state['corpses'] if c['spawn_key']=='K07/fowl/01' and c['loot_state']=='pending')
                    corpse,wire=drop['wire_id'],drop['loot_wire_id']
                    item=dict(wire_id=wire,definition_id=135,quantity=1)
                    self.packet(struct.pack('<II',0x32c,corpse))
                    self.packet(pickup(item,corpse));self.packet(place(item,0,0,1))
                    owned=next(i for i in self.state['character']['items'] if i['wire_id']==wire)
                    # A nearby hostile rat can interrupt Medicine. Retreat past
                    # its leash before examining loot, as normal play requires.
                    pose(3744,3696);self.tick(.01)
                    before=self.state['character']['knowledge_xp'][11]
                    use();self.assertEqual(self.state.get('medicine_cast'),1200)
                    self.tick(1.001);inspected+=1
                    self.assertEqual(self.state['character']['knowledge_xp'][11],before+10)
                    self.assertEqual(self.sql('SELECT examined FROM medicine_items WHERE wire_id=?',(wire,)),[(1,)])
                    if owned.get('germ') is not None:
                        before=self.state['character']['knowledge_xp'][11]
                        use(1201,wire)
                        if before<EXPERIENCE[11]:
                            self.assertNotIn('medicine_cast',self.state)
                        else:
                            self.assertEqual(self.state.get('medicine_cast'),1201)
                            self.tick(1.001);disinfected+=1
                            self.assertEqual(self.state['character']['knowledge_xp'][11],before+10)
                            self.assertNotIn('germ',next(i for i in self.state['character']['items'] if i['wire_id']==wire))
                    if kills%25==0:sell_food()
                milestones.append(dict(level=milestone,kills=kills,inspected=inspected,
                    disinfected=disinfected,xp=self.state['character']['knowledge_xp'][11]))
                print('Medicine milestone:',json.dumps(milestones[-1]),flush=True)
                self.assertEqual(self.state['character']['knowledge_xp'][11],100+10*(inspected+disinfected))
                self.now+=2
        with self.running(extra_args=campaign.FLAGS):
            before=self.state['character'];self.assertEqual(before['knowledge_xp'][11],milestones[-1]['xp'])
            # Later stat growth can finish chicken hunts without taking damage.
            # Obtain an actual hostile hit rather than assuming injury or
            # writing HP directly just to make first aid pass.
            rat=next(t for t in self.state['targets'] if t['spawn_key']=='K07/rat/01')
            pose(rat['x']-40,rat['y']);full_hp=before['hp']
            for _ in range(40):
                self.tick(.1)
                if self.state['character']['hp']<full_hp:break
            else:self.fail('hostile rat did not inflict a real wound')
            pose(3744,3696);self.tick(.01);before=self.state['character']
            self.assertLess(before['hp'],max(30,before['base_levels'][3]*4))
            use(1202,before['object_id']);self.assertEqual(self.state.get('medicine_cast'),1202)
            self.tick(1.001)
            self.assertGreater(self.state['character']['hp'],before['hp'])
            self.assertEqual(self.state['character']['knowledge_xp'][11],before['knowledge_xp'][11]+3)
            committed=self.state['character']
        with self.running(extra_args=campaign.FLAGS):
            self.assertEqual(self.state['character']['knowledge_xp'][11],committed['knowledge_xp'][11])
            self.assertEqual(self.state['character']['hp'],committed['hp'])
        self.assertEqual(self.sql('PRAGMA foreign_key_check'),[])
        self.assertEqual(self.sql('PRAGMA integrity_check'),[('ok',)])
        print('Medicine progression:',json.dumps(milestones),flush=True)

    def test_native_request_delays_once_then_emits_detection_and_growth(self):
        item=self.food();self.sql('UPDATE knowledge_progress SET experience=169 WHERE knowledge_id=11')
        with self.running():
            before=self.snapshot();self.cast();self.cast()
            self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.state['medicine_cast'],1200)
            self.tick(.999);self.assertEqual(self.snapshot(),before)
            out=self.tick(.002);saved=self.state['character'];player=saved['object_id']
            self.assertNotIn('medicine_cast',self.state)
            self.assertEqual(saved['knowledge_xp'][11],179)
            self.assertEqual(self.state['client_effects'],{'1200':1})
            self.assertTrue(any(event(player,0x1c,struct.pack('<II',1200,player)).hex() in frame for frame in out['frames']))
            self.assertTrue(any(event(player,0x59,struct.pack('<BI',11,179)).hex() in frame for frame in out['frames']))
            self.assertEqual(next(i for i in saved['items'] if i['wire_id']==item)['germ'],492)
            self.cast();self.tick(1.001)
            self.assertEqual(self.state['character']['knowledge_xp'][11],179)

    def test_movement_drag_attack_and_disconnect_cancel_first_aid(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=11',(EXPERIENCE[21],))
        with self.running():
            target=self.state['character']['object_id'];xp=self.state['character']['knowledge_xp'][11]
            self.cast(1202,target);self.packet(move_action(path=((4210,3696),)));self.tick(1.001)
            self.assertNotIn('medicine_cast',self.state)
            self.cast(1202,target);self.packet(struct.pack('<IBB',0x21e,0,1));self.tick(1.001)
            self.assertNotIn('medicine_cast',self.state)
            self.cast(1202,target)
            item=next(i for i in self.state['character']['items'] if i['definition_id']==803)
            self.packet(pickup(item,target));self.tick(1.001)
            self.assertNotIn('medicine_cast',self.state)
            self.packet(place(item,0,item['slot'],1))
            self.cast(1202,target);self.ok('attack',target=self.target['wire_id']);self.tick(1.001)
            self.assertNotIn('medicine_cast',self.state)
            self.assertEqual(self.state['character']['knowledge_xp'][11],xp)
            self.assertEqual(self.sql('SELECT * FROM medicine_cooldowns'),[])
            self.cast(1202,target)
        with self.running():
            self.tick(1.001);self.assertNotIn('medicine_cast',self.state)
            self.assertEqual(self.state['character']['knowledge_xp'][11],xp)
            self.assertEqual(self.sql('SELECT * FROM medicine_cooldowns'),[])

    def test_disinfection_original_update_and_first_aid_cooldown_after_reconnect(self):
        item=self.food();self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=11',(EXPERIENCE[21],))
        with self.running():
            self.cast(1201,item);out=self.tick(1.001);player=self.state['character']['object_id']
            update=event(player,0x28,struct.pack('<IHi',item,3,-1)+b'\0')
            self.assertTrue(any(update.hex() in frame for frame in out['frames']))
            self.assertNotIn('germ',next(i for i in self.state['character']['items'] if i['wire_id']==item))
            hp=self.state['character']['hp'];self.cast(1202,player);out=self.tick(1.001)
            self.assertGreater(self.state['character']['hp'],hp)
            xp=self.state['character']['knowledge_xp'][11]
        with self.running():
            self.cast(1202,player);self.tick(1.001)
            self.assertEqual(self.state['character']['knowledge_xp'][11],xp)
            self.assertNotIn('medicine_cast',self.state)

    def test_invalid_origin_held_item_and_concurrent_fireball_do_not_change_medicine(self):
        self.food();self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=11',(EXPERIENCE[21],))
        with self.running():
            before=self.snapshot()
            for kwargs in ({'mode':1},{'path':((4300,3696),)}):self.cast(**kwargs)
            self.cast(1202,self.target['wire_id'])
            self.assertEqual(self.snapshot(),before)
            self.cast();self.packet(fireball.action(self.target['wire_id']))
            self.assertIsNone(self.state['casting_target']);self.tick(1.001)
            xp=self.state['character']['knowledge_xp'][11]
            self.packet(fireball.action(self.target['wire_id']));self.cast(1202,1000001)
            self.assertEqual(self.state['casting_target'],self.target['wire_id'])
            self.assertNotIn('medicine_cast',self.state)
            self.assertEqual(self.state['character']['knowledge_xp'][11],xp)

    def test_detection_sixty_second_monotonic_expiry_ready_and_reconnect(self):
        self.food()
        with self.running():
            self.cast();self.tick(1.001);cast_epoch=1000000+round((self.now-100)*1000)
            self.now+=31;self.ok('tick',epoch_ms=cast_epoch)
            self.assertEqual(self.state['client_effects'],{'1200':1})
            self.now+=29.001;out=self.ok('tick',epoch_ms=cast_epoch)
            self.assertEqual(self.state['client_effects'],{})
            self.assertEqual(self.state['character']['active_effects'],[])
            self.cast();self.tick(1.001)
            self.now+=50;self.ok('command',text='travel k08');self.now+=11;self.packet(READY)
            self.assertEqual(self.state['client_effects'],{})
        with self.running():
            self.assertEqual(self.state['client_effects'],{})

    def test_delayed_sql_failure_changes_nothing_and_retry_succeeds(self):
        item=self.food()
        with self.running():
            self.cast()
            self.sql("CREATE TRIGGER fail_cooldown BEFORE INSERT ON medicine_cooldowns BEGIN SELECT RAISE(ABORT,'cooldown'); END")
            before=self.snapshot();self.now+=1.001
            self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_cooldown');self.cast();self.tick(1.001)
            self.assertEqual(self.state['character']['knowledge_xp'][11],110)
            self.assertEqual(self.sql('SELECT examined FROM medicine_items WHERE wire_id=?',(item,)),[(1,)])

    def test_infected_corpse_move_sends_committed_owner_item_update(self):
        self.sql('UPDATE encounters SET generation=3,hp=1 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.ok('attack',target=self.target['wire_id'])
            corpse=self.state['corpses'][0];item={'wire_id':corpse['loot_wire_id'],'definition_id':135,'quantity':1}
            self.packet(struct.pack('<II',0x32c,corpse['wire_id']))
            self.packet(pickup(item,corpse['wire_id']));out=self.packet(place(item,0,0,1))
            player=self.state['character']['object_id']
            update=event(player,0x28,struct.pack('<IHi',item['wire_id'],3,492)+b'\0')
            self.assertTrue(any(update.hex() in frame for frame in out['frames']))
            self.assertEqual(next(i for i in self.state['character']['items'] if i['wire_id']==item['wire_id'])['germ'],492)
        with self.running():
            self.assertEqual(next(i for i in self.state['character']['items'] if i['wire_id']==item['wire_id'])['germ'],492)

    def test_incoming_monster_hit_interrupts_unpaid_first_aid(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=11',(EXPERIENCE[21],))
        self.sql('UPDATE encounters SET x=4256,y=3696 WHERE definition_id=209')
        with self.running(('--monster-ai','--projectile-control','--arrow-control')):
            xp=self.state['character']['knowledge_xp'][11]
            hp=self.state['character']['hp']
            self.cast(1202,1000001)
            from test_cast_feedback import notices
            out=[self.tick(.1),self.tick(.4),self.tick(.6)]
            self.assertEqual(sum(notices(row) for row in out),1)
            self.assertLess(self.state['character']['hp'],hp)
            self.assertNotIn('medicine_cast',self.state)
            self.assertEqual(self.state['character']['knowledge_xp'][11],xp)
            self.assertEqual(self.sql('SELECT * FROM medicine_cooldowns'),[])


class MedicineTcpTests(unittest.TestCase):
    setUpClass=classmethod(tcp.RustServerTests.setUpClass.__func__)
    setUp=tcp.RustServerTests.setUp
    server=tcp.RustServerTests.server
    exchange=tcp.RustServerTests.exchange
    enter=tcp.RustServerTests.enter

    def test_fragmented_detection_duplicate_disconnect_and_server_restart(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO items VALUES(100000900,1,135,1,0,2,0,NULL)')
        def saved():
            with self.store.connect() as db:
                return (db.execute('SELECT experience FROM knowledge_progress WHERE knowledge_id=11').fetchone()[0],
                    [tuple(r) for r in db.execute('SELECT ability_id,generation,state FROM ability_effects ORDER BY ability_id')])
        with self.server(level=9):
            self.assertEqual(self.ready['startup']['migration']['to_version'],12)
            self.assertEqual(self.ready['startup']['migration']['from_version'],7)
            self.assertTrue(Path(self.ready['startup']['migration']['backup']).is_file())
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock);self.enter(sock)
                request=cat_action(args=((7,1200),))
                self.exchange(sock,request,fragmented=True)
                self.exchange(sock,request)
                deadline=time.monotonic()+4
                while saved()[0]==100 and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertEqual(saved(),(110,[(1200,1,'ACTIVE')]))
                committed=saved();self.exchange(sock,request)
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(4096):pass
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock)
                replies=self.enter(sock)
                self.assertTrue(any(struct.pack('<III',1,1200,0) in w for w in replies))
                self.assertEqual(saved(),committed)
        with self.server(level=9):
            self.assertEqual(self.ready['startup']['migration']['from_version'],12)
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock);self.enter(sock)
                self.assertEqual(saved(),committed)


class MedicineContractsTests(unittest.TestCase):
    setUpClass=classmethod(compatibility.RustCompatibilityTests.setUpClass.__func__)
    compare=compatibility.RustCompatibilityTests.compare

    def test_original_input_effect_item_update_growth_and_hp(self):
        result={}
        medicine_probe(result)
        self.assertEqual(len(result['input_cases']),6)
        self.assertEqual(result['input_cases'][-1]['actions'][0]['args'],
                         [(7,1202),(5,1000007)])
        bag=result['input_cases'][3]
        self.assertTrue(bag['bag_item_and_cursors_unchanged'])
        self.assertEqual([r['slot'] for r in bag['bag_boundaries']],[6,7,13,41])
        self.assertEqual(result['infection_display']['palette_index'],18)
        self.assertTrue(result['infection_display']['in_place_update_preserves_item_pointer'])
        self.assertEqual(result['health_response']['absolute_hp'],42)

    def test_rust_growth_matches_original_native_for_all_races(self):
        evidence=json.loads((ROOT/'arcane/data/knowledge-evidence.json').read_text(encoding='utf-8'))
        threshold=evidence['experience_table'][2]['values'][0]
        rows={r['symbol']:r['id'] for r in evidence['ability_symbols']}
        reqs={rows[name]:level for name,level in (
            ('II_MEDICINE_FIND_INFECTEDITEM',1),('II_MEDICINE_DISINFECTION',11),
            ('II_MEDICINE_FIRSTAID',21),('II_MEDICINE_CURE_DISEASE',31),('II_MEDICINE_CURE_POISON',41))}
        cases=[]
        for race in range(11):
            for stats in ([15,16,17,18],[1,2,3,4],[90,90,90,80],[99,99,99,52]):
                ch=protocol.NativeProtocolTests().character()
                ch['appearance'][:4]=stats;ch['appearance'][10]=race
                c,ch=prepared(ch);before=base_points(c)
                c.dispatch(ch['object_id'],[event(ch['object_id'],0x59,struct.pack('<BI',11,threshold))])
                after=base_points(c)
                for ability,required in reqs.items():
                    cases.append((dict(op='medicine_rules',race=race,points=[int(x) for x in before],ability=ability),
                        dict(knowledge_id=11,cap=100 if race==3 else 50,
                             growth=[int(x) for x in after],required_level=required)))
        self.compare(cases)

    def test_rust_infection_wire_matches_original_writer(self):
        cases=[]
        for owner,item in ((1,2),(1000007,2000777),(0x7ffffffe,0x7ffffffd)):
            for germ in (None,*range(491,500)):
                c=NativeCodec()
                original=c.player({8:item,12:(3,2),16:-1 if germ is None else germ},
                                  strings={20:''},address=0x44d500)
                cases.append((dict(op='item_infection',owner=owner,item=item,germ=germ),
                              (struct.pack('<I',owner)+original).hex()))
        self.compare(cases)

    def test_invalid_contracts_reject_without_encoding(self):
        base=dict(op='medicine_rules',race=0,points=[28,31,35,38],ability=1202)
        cases=[(dict(base,**change),None) for change in (
            dict(ability=1205),dict(ability=1270),dict(race=11),dict(race=-1),
            dict(points=[1201,0,0,0]),dict(points=[1,2,3]))]
        base=dict(op='item_infection',owner=1,item=2,germ=492)
        cases.extend((dict(base,**change),None) for change in (
            dict(owner=0),dict(item=0),dict(owner=0x7fffffff),dict(item=0x7fffffff),
            dict(germ=0),dict(germ=490),dict(germ=500),dict(germ=-1),dict(germ=65536)))
        self.compare(cases)


if __name__=='__main__':
    unittest.main()
