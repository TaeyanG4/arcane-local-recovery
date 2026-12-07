"""Version 1.1.0: original food/PP/disease contracts; no GUI, sockets or actual saves."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
import sqlite3
import struct
import socket
import time
import contextlib
import io
import runpy
from contextlib import closing
import test_rust_compat as compatibility
import test_native_protocol as protocol
import test_rust_migration as migration
import test_medicine as medicine
import test_fireball as fireball
import test_dungeon_campaign as campaign
import test_rust_server as tcp
import test_city_supply as city
from test_cat_soul import cat_action
from test_local_world import target_action
from test_native_menu import body_request, intent_request, token_from_body
from test_rust_store import APPEARANCE
from test_rust_world import READY, pickup, place

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
from probe_skill_integration import nutrition_probe,food_cure_probe,prepared,effect_event,SkillCodec

MEDICINE_KEY='식중독약 구입 (50골드)'


class NutritionContractsTests(unittest.TestCase):
    setUpClass=classmethod(compatibility.RustCompatibilityTests.setUpClass.__func__)
    compare=compatibility.RustCompatibilityTests.compare

    def rust(self,requests):
        p=subprocess.run([str(self.binary)],input=''.join(json.dumps(r)+'\n' for r in requests),
            text=True,encoding='utf-8',capture_output=True,timeout=60,check=True)
        self.assertEqual(p.stderr,'')
        rows=[json.loads(line) for line in p.stdout.splitlines()]
        self.assertEqual(len(rows),len(requests))
        for row in rows:self.assertIn('ok',row)
        return [row['ok'] for row in rows]

    def test_original_food_input_consumption_pp_and_disease(self):
        result={};nutrition_probe(result)
        food=result['properties']['II_FOOD_CHICKENMEAT']['fields']
        self.assertEqual((food['32'],food['34'],food['74']),
                         ('DST_CURRENT_PP','28','SndActionEatFood.wav'))
        self.assertEqual([r['slot'] for r in result['food_inputs']],[0,6,13,41])
        for row in result['food_inputs']:
            self.assertEqual(row['actions'][0]['args'],[(5,2000777)])
            self.assertTrue(row['consumed_response']['hp_mp_unchanged'])
        disease=result['disease']
        self.assertEqual(disease['attached']['infection'],2)
        self.assertEqual(disease['attached']['poison'],0)
        self.assertEqual(disease['coexisting_effect_count'],4)
        self.assertEqual(disease['removed'],disease['before'])

    def test_original_medicine_use_cleanup_and_rust_full_live_item(self):
        result={};food_cure_probe(result)
        self.assertEqual([r['container'] for r in result['cases']],[0,2])
        for row in result['cases']:
            self.assertTrue(row['cursors_cleared'])
            self.assertEqual(row['after'],{k:v for k,v in dict(row['before'],infection=0).items() if k!='quantity'})
        for container,slot in ((0,0),(0,41),(2,0),(2,20)):
            for quantity in (1,2,5):
                ch=protocol.NativeProtocolTests().character()
                item=dict(wire_id=100000174,definition_id=174,quantity=quantity,container=container,slot=slot,color=0)
                ch['items']=[item];ch['nutrition']=dict(pp=17,food_poisoned=True)
                raw=bytes.fromhex(self.rust([dict(op='player',character=ch,preview=False)])[0])
                c,_=prepared(ch,raw);self.assertEqual(c.write_actor(),raw)
                if container==0 and slot==0:
                    empty=dict(ch,items=[])
                    c,_=prepared(empty,bytes.fromhex(self.rust([dict(op='player',character=empty,preview=False)])[0]))
                    event=bytes.fromhex(self.rust([dict(op='live_item_add',player=ch['object_id'],item=item)])[0])
                    c.dispatch(ch['object_id'],[event]);self.assertEqual(c.write_actor(),raw)

    def test_rust_pp_maximum_matches_original_races_stats_and_soul_modifiers(self):
        cases=[]
        for race in range(11):
            for stats in ([15,16,17,18],[90,90,90,80]):
                ch=protocol.NativeProtocolTests().character()
                ch['appearance'][:4]=stats;ch['appearance'][10]=race
                c,ch=prepared(ch);p=c.actor
                for effects in ((),(1270,),(1270,1272),(1272,)):
                    for ability in (1270,1272):
                        present=c.call(0x47cd20,c.get(p+0x49d0),[ability])!=0
                        if present != (ability in effects):
                            c.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1c if ability in effects else 0x1d,ability)])
                    cases.append((dict(op='maximum_pp',strength=c.call(0x4831a0,p),
                                      dexterity=c.call(0x483210,p)),c.call(0x482b00,p)))
        self.compare(cases)

    def test_rust_live_resources_and_disease_are_consumed_by_native_dispatcher(self):
        c,ch=prepared();p=c.actor;owner=ch['object_id']
        requests=[dict(op='physical_power',object=owner,value=v) for v in (0,17,63,32767)]
        requests.extend(dict(op='food_poison_effect',object=owner,kind=k) for k in (0x1c,0x1d))
        for index,wire in enumerate(self.rust(requests)):
            hp=bytes(c.uc.mem_read(p+0x66,2));mp=c.get(p+0x4500)
            c.dispatch(owner,[bytes.fromhex(wire)])
            self.assertEqual(bytes(c.uc.mem_read(p+0x66,2)),hp)
            self.assertEqual(c.get(p+0x4500),mp)
            if index<4:self.assertEqual(c.get(p+0x44fc),min(requests[index]['value'],63))
            else:
                self.assertEqual(c.call(0x483140,p),2 if index==4 else 0)
                self.assertEqual(c.call(0x483110,p),64 if index==4 else 0)
                self.assertEqual(c.call(0x483130,p),0)

    def test_rust_full_and_preview_nutrition_matches_native_reader_writer(self):
        requests=[];characters=[]
        for pp,poisoned,effects in ((0,False,()),(17,True,()),(63,True,(1200,1270,1272)),(28,False,(1270,))):
            ch=protocol.NativeProtocolTests().character()
            ch['nutrition']=dict(pp=pp,food_poisoned=poisoned)
            ch['active_effects']=[dict(ability_id=a,state='ACTIVE') for a in effects]
            for preview in (False,True):
                requests.append(dict(op='player',character=ch,preview=preview));characters.append((ch,preview))
        for (ch,preview),wire in zip(characters,self.rust(requests)):
            raw=bytes.fromhex(wire)
            if preview:
                c=SkillCodec();c.construct();c.read_into(raw)
            else:c,_=prepared(ch,raw)
            self.assertEqual(c.write_actor(),raw)
            self.assertEqual(c.get(c.actor+0x44fc),ch['nutrition']['pp'])
            self.assertEqual(c.call(0x483140,c.actor),2 if ch['nutrition']['food_poisoned'] and not preview else 0)
            self.assertEqual(c.call(0x483130,c.actor),0)
            self.assertEqual(c.get(c.get(c.actor+0x49d0)+0x18),
                0 if preview else len(ch['active_effects'])+ch['nutrition']['food_poisoned'])

    def test_invalid_wire_states_and_native_resource_range_rejected(self):
        cases=[]
        for value in (-1,32768,65536,True,1.5):
            cases.append((dict(op='physical_power',object=1,value=value),None))
        for identity in (0,0x7fffffff,0xffffffff):
            cases.extend((dict(op=op,object=identity,**args),None) for op,args in (
                ('physical_power',dict(value=1)),('food_poison_effect',dict(kind=0x1c))))
        for kind in (0,0x1b,0x1e,255):
            cases.append((dict(op='food_poison_effect',object=1,kind=kind),None))
        for strength,dexterity in ((-1,1),(1,-1),(65535,1),(1,65535),(65536,0)):
            cases.append((dict(op='maximum_pp',strength=strength,dexterity=dexterity),None))
        ch=protocol.NativeProtocolTests().character()
        for nutrition in (dict(pp=32768,food_poisoned=False),dict(pp=-1,food_poisoned=True),dict(pp=1,food_poisoned=True,unknown=1)):
            cases.append((dict(op='player',character=dict(ch,nutrition=nutrition),preview=False),None))
        cases.append((dict(op='player',character=dict(ch,npc=True,nutrition=dict(pp=1,food_poisoned=True)),preview=False),None))
        self.compare(cases)


class NutritionMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup
    store=campaign.CampaignWorldTests.store

    def test_versions_one_to_eleven_backup_preserve_rows_and_seed_once(self):
        for version in range(1,12):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3';self.seed(min(version,7))
                if version>=8:
                    self.run_command({8:'migrate-dungeon-store',9:'migrate-campaign-store',10:'migrate-support-store',11:'migrate-medicine-store'}[version])
                before=migration.snapshot(self.path,schema=True)
                result=self.run_command('migrate-nutrition-store')
                self.assertEqual((result['from_version'],result['to_version']),(version,12))
                self.check_backup(result['backup'],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=7:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(before[key],after[key],key)
                saved=self.store(dict(op='list'))[0]['ok']
                for c in saved:
                    self.assertEqual(c['nutrition'],dict(pp=min(100,c['base_levels'][0]+3*c['base_levels'][1]),food_poisoned=False))
                for command in ('migrate-nutrition-store','migrate-medicine-store','migrate-store'):
                    self.assertIsNone(self.run_command(command)['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_empty_creation_and_migration_failure_rollback(self):
        self.assertEqual(self.run_command('migrate-nutrition-store'),dict(from_version=0,to_version=12,backup=None,npc_owners=[]))
        c=self.store(dict(op='create',slot=0,name='영양검사',appearance=APPEARANCE))[0]['ok']
        self.assertEqual(c['nutrition']['pp'],c['base_levels'][0]+3*c['base_levels'][1])
        self.path=self.root/'collision'/'save.sqlite3';self.seed();self.run_command('migrate-medicine-store')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE character_nutrition(blocked INTEGER)');db.commit()
        before=migration.snapshot(self.path,schema=True)
        self.run_command('migrate-nutrition-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.assertTrue(any(migration.snapshot(p,schema=True)==before for p in (self.path.parent/'backups').glob('*.sqlite3')))

    def test_forged_version_missing_owner_and_overmaximum_are_refused(self):
        for name in ('forged','missing','overmaximum'):
            self.path=self.root/name/'save.sqlite3';self.seed();self.run_command('migrate-medicine-store')
            if name!='forged':self.run_command('migrate-nutrition-store')
            with closing(sqlite3.connect(self.path)) as db:
                db.execute({'forged':'PRAGMA user_version=12','missing':'DELETE FROM character_nutrition WHERE owner_id=1','overmaximum':'UPDATE character_nutrition SET pp=32767 WHERE owner_id=1'}[name]);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-nutrition-store',success=False)
            self.run_command('check-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)


class NutritionStoreTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    store=campaign.CampaignWorldTests.store
    sql=medicine.MedicineStoreTests.sql
    saved=medicine.MedicineStoreTests.saved
    snapshot=medicine.MedicineStoreTests.snapshot
    food=medicine.MedicineStoreTests.food

    def setUp(self):
        migration.RustMigrationTests.setUp(self);self.seed()
        self.run_command('migrate-nutrition-store')
        self.sql("UPDATE characters SET map='K07',x=4208,y=3696,hp=30")
        self.sql('UPDATE character_nutrition SET pp=1 WHERE owner_id=1')

    def eat(self,item,now=1000000,owner=1,revision=None):
        return self.store(dict(op='food',use=dict(owner=owner,revision=self.saved(owner-1)['revision'] if revision is None else revision,wire_id=item,epoch_ms=now)))[0]

    def attack(self,target=None,now=1000000):
        rows=self.store(dict(op='ensure_encounters',owner=1,map='K07'))[0]['ok']
        t=next(t for t in rows if t['definition_id']==205) if target is None else target
        self.sql('UPDATE characters SET x=?,y=? WHERE id=1',(t['x'],t['y']))
        return self.store(dict(op='attack',owner=1,revision=self.saved()['revision'],target_id=t['wire_id'],target_revision=t['revision'],epoch_ms=now))[0]

    def test_clean_and_infected_food_consume_once_preserve_hp_mp_and_reopen(self):
        item=self.food(germ=None);before=self.saved();c=self.eat(item)['ok']
        self.assertEqual(c['nutrition'],dict(pp=29,food_poisoned=False))
        self.assertEqual((c['hp'],c['mp']),(before['hp'],before['mp']))
        self.assertEqual(c['revision'],before['revision']+1)
        state=self.snapshot();self.assertIn('error',self.eat(item));self.assertEqual(self.snapshot(),state)
        infected=self.food(item+1,3,492,container=2)
        c=self.eat(infected,1001000)['ok'];self.assertTrue(c['nutrition']['food_poisoned'])
        self.assertEqual(self.sql('SELECT * FROM medicine_items'),[])
        self.assertEqual(self.saved()['nutrition'],c['nutrition'])
        # HP potion/heal/first aid do not secretly cure the independent disease.
        c=self.store(dict(op='heal',owner=1,revision=c['revision']))[0]['ok']
        self.assertTrue(c['nutrition']['food_poisoned'])
        self.assertEqual(c['nutrition']['pp'],self.saved()['nutrition']['pp'])

    def test_full_pp_wrong_owner_clock_and_second_food_cooldown_are_non_consuming(self):
        item=self.food(germ=492);other=self.food(item+1,3,None)
        maximum=self.saved()['base_levels'][0]+3*self.saved()['base_levels'][1]
        self.sql('UPDATE character_nutrition SET pp=? WHERE owner_id=1',(maximum,))
        before=self.snapshot();self.assertIn('error',self.eat(item));self.assertEqual(self.snapshot(),before)
        self.sql('UPDATE character_nutrition SET pp=0 WHERE owner_id=1')
        before=self.snapshot()
        for kwargs in ({'owner':2},{'revision':-1},{'now':-1}):
            self.assertIn('error',self.eat(item,**kwargs));self.assertEqual(self.snapshot(),before)
        self.assertIn('ok',self.eat(item));before=self.snapshot()
        for now in (999999,1000000,1000999):
            self.assertIn('error',self.eat(other,now));self.assertEqual(self.snapshot(),before)
        self.assertIn('ok',self.eat(other,1001000))

    def test_late_failure_rolls_back_food_germ_pp_disease_and_revision(self):
        item=self.food()
        self.sql("CREATE TRIGGER fail_nutrition BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'last write'); END")
        before=self.snapshot();self.assertIn('error',self.eat(item));self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_nutrition');self.assertIn('ok',self.eat(item))

    def test_melee_exhaustion_infection_and_transaction_failure(self):
        result=self.attack()['ok'];normal=result[2]
        self.assertEqual(result[0]['nutrition']['pp'],0)
        weak=self.attack()['ok'];self.assertEqual(weak[2],max(1,normal//2))
        item=self.food();c=self.eat(item)['ok'];self.assertEqual(c['nutrition']['pp'],28)
        sick=self.attack()['ok'];self.assertEqual(sick[2],weak[2]);self.assertEqual(sick[0]['nutrition']['pp'],27)
        self.sql("CREATE TRIGGER fail_attack BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'last write'); END")
        before=self.snapshot();self.assertIn('error',self.attack());self.assertEqual(self.snapshot(),before)

    def test_soul_expiration_clamps_pp_permanently_and_rolls_back_as_one(self):
        self.sql("INSERT INTO ability_effects VALUES(1,1270,1,'ACTIVE',1000000,1030000,1000000)")
        base=self.saved()['base_levels'];maximum=base[0]+3*base[1]
        self.sql('UPDATE character_nutrition SET pp=? WHERE owner_id=1',(maximum+15,))
        args=dict(op='expire_support',owner=1,revision=self.saved()['revision'],now_ms=1030000,force=[])
        self.sql("CREATE TRIGGER fail_expire BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'last write'); END")
        before=self.snapshot();self.assertIn('error',self.store(args)[0]);self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER fail_expire');c=self.store(args)[0]['ok'][0]
        self.assertEqual(c['nutrition']['pp'],maximum)
        self.sql("UPDATE ability_effects SET state='ACTIVE',cast_at_epoch_ms=1030000,expires_at_epoch_ms=1060000,last_seen_epoch_ms=1030000")
        self.assertEqual(self.saved()['nutrition']['pp'],maximum)


    def test_disinfection_prevents_foodborne_infection_without_lowering_requirement(self):
        item=self.food()
        self.sql('UPDATE knowledge_progress SET experience=? WHERE owner_id=1 AND knowledge_id=11',(medicine.EXPERIENCE[11],))
        result=self.store(dict(op='use_medicine',use=dict(owner=1,revision=self.saved()['revision'],ability=1201,target=item,epoch_ms=1000000)))[0]['ok']
        self.assertIsNone(result['changed_item'].get('germ'))
        c=self.eat(item)['ok'];self.assertEqual(c['nutrition'],dict(pp=29,food_poisoned=False))


class NutritionWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=medicine.MedicineStoreTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    running=fireball.FireballTests.running
    food=medicine.MedicineStoreTests.food

    def setUp(self):
        fireball.FireballTests.setUp(self)
        p=subprocess.run([str(medicine.SERVER),'migrate-nutrition-store','--save',str(self.path)],capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode,0,p.stderr)
        self.sql('UPDATE character_nutrition SET pp=1')

    def eat(self,item,**kwargs):return self.packet(cat_action(args=((5,item),),**kwargs))

    def test_native_action_cleanup_resource_disease_reconnect_and_travel(self):
        item=self.food()
        with self.running():
            before=self.state['character'];owner=before['object_id'];out=self.eat(item)
            c=self.state['character'];self.assertEqual(c['nutrition'],dict(pp=29,food_poisoned=True))
            wire=''.join(out['frames'])
            positions=[wire.index(struct.pack('<IB',owner,kind).hex()+body) for kind,body in (
                (0x20,''),(0x22,struct.pack('<I',item).hex()),(0x19,struct.pack('<Bh',37,29).hex()),(0x1c,''))]
            self.assertEqual(positions,sorted(positions))
            before=self.snapshot();self.eat(item);self.assertEqual(self.snapshot(),before)
            self.ok('command',text='travel k08');self.packet(READY)
            self.assertEqual(self.state['character']['nutrition'],c['nutrition'])
        with self.running():
            self.assertEqual(self.state['character']['nutrition'],c['nutrition'])
            ch=self.state['character']
            p=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],input=json.dumps(dict(op='player',character=ch,preview=False))+'\n',capture_output=True,text=True,encoding='utf-8',timeout=15,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
            raw=bytes.fromhex(json.loads(p.stdout)['ok']);codec,_=prepared(ch,raw)
            self.assertEqual(codec.get(codec.actor+0x44fc),29)
            self.assertEqual(codec.call(0x483140,codec.actor),2)

    def test_held_item_invalid_path_and_save_failure_never_consume(self):
        item=self.food()
        with self.running():
            before=self.snapshot()
            self.eat(item,mode=1);self.eat(item,path=((4300,3696),))
            self.assertEqual(self.snapshot(),before)
            self.packet(pickup(dict(wire_id=item,definition_id=135,quantity=1),1000001))
            self.eat(item);self.assertEqual(self.snapshot(),before)
        with self.running():
            self.sql("CREATE TRIGGER fail_eat BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'last write'); END")
            before=self.snapshot()
            self.assertIn('error',self.request('packet',hex=cat_action(args=((5,item),)).hex()))
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_eat');self.eat(item)
            self.assertTrue(self.state['character']['nutrition']['food_poisoned'])


class FoodMedicineStoreTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=NutritionStoreTests.setUp
    seed=NutritionStoreTests.seed
    run_command=NutritionStoreTests.run_command
    store=NutritionStoreTests.store
    sql=NutritionStoreTests.sql
    saved=NutritionStoreTests.saved
    snapshot=NutritionStoreTests.snapshot
    food=NutritionStoreTests.food
    eat=NutritionStoreTests.eat

    def merchant(self,key='K07/pharmacist'):
        rows=self.store(dict(op='npcs',owner=1,map=key[:3],city_supply=True))[0]['ok']
        npc=next(n for n in rows if n['npc_key']==key)
        self.sql('UPDATE characters SET map=?,x=?,y=?,battle_mode=0,gold=1000 WHERE id=1',(npc['map'],npc['x'],npc['y']))
        return npc

    def buy(self,npc,**changes):
        request=dict(owner=1,revision=self.saved()['revision'],request_key='a'*32,quantity=1,
            definition_id=174,target_wire_id=None,stock_wire_id=0,npc_wire_id=npc['wire_id'],npc_key=npc['npc_key'])
        request.update(changes)
        return self.store(dict(op='buy_food_medicine',buy=request))[0]

    def cure(self,item,**changes):
        request=dict(owner=1,revision=self.saved()['revision'],wire_id=item,epoch_ms=1000000)
        request.update(changes)
        return self.store(dict(op='food_medicine',use=request))[0]

    def test_all_four_merchants_receipt_refill_and_quick_slot(self):
        for index,key in enumerate(('K07/pharmacist','L12/jamie','M07/karim','I09/drugseller')):
            npc=self.merchant(key)
            item=self.sql('SELECT wire_id FROM items WHERE owner_id=1 AND definition_id=174')
            result=self.buy(npc,request_key=f'{index:032x}',target_wire_id=item[0][0] if item else None)['ok']
            self.assertEqual(result[0]['gold'],950)
            medicine_item=next(i for i in result[0]['items'] if i['definition_id']==174)
            self.assertEqual(medicine_item['quantity'],index+1)
            before=self.snapshot()
            retried=self.buy(npc,request_key=f'{index:032x}',revision=-1)['ok']
            self.assertEqual(retried[1:],[None,True]);self.assertEqual(self.snapshot(),before)
            if index==0:
                self.assertIn('ok',self.store(dict(op='move',owner=1,revision=result[0]['revision'],wire_id=medicine_item['wire_id'],source=[0,medicine_item['slot']],destination=[2,19]))[0])
        self.assertEqual(self.sql('SELECT quantity,container,slot FROM items WHERE definition_id=174'),[(4,2,19)])
        self.assertEqual(self.sql('SELECT count(*),sum(gold_delta) FROM trade_receipts WHERE definition_id=174'),[(4,-200)])

    def test_purchase_guards_full_bag_full_stack_and_late_rollback(self):
        npc=self.merchant()
        for changes in ({'revision':-1},{'owner':2},{'npc_wire_id':1},{'npc_key':'K07/food'},
                        {'definition_id':191},{'quantity':0},{'quantity':6},{'request_key':'bad!'}):
            before=self.snapshot();self.assertIn('error',self.buy(npc,**changes));self.assertEqual(self.snapshot(),before)
        for bad,restore in (('gold=49','gold=1000'),('battle_mode=1','battle_mode=0'),('hp=0','hp=30'),('x=1','x=2683')):
            self.sql('UPDATE characters SET '+bad+' WHERE id=1');before=self.snapshot()
            self.assertIn('error',self.buy(npc));self.assertEqual(self.snapshot(),before)
            self.sql('UPDATE characters SET '+restore+' WHERE id=1')
        for table,event in (('items','INSERT'),('trade_receipts','INSERT'),('characters','UPDATE'),('item_allocator','UPDATE')):
            self.sql(f"CREATE TRIGGER abort_supply BEFORE {event} ON {table} BEGIN SELECT RAISE(ABORT,'supply'); END")
            before=self.snapshot();self.assertIn('error',self.buy(npc));self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER abort_supply')
        used={r[0] for r in self.sql('SELECT slot FROM items WHERE owner_id=1 AND container=0')}
        for slot in set(range(42))-used:self.food(120000000+slot,slot,None)
        before=self.snapshot();self.assertIn('error',self.buy(npc));self.assertEqual(self.snapshot(),before)
        self.sql('DELETE FROM items WHERE wire_id BETWEEN 120000000 AND 120000041')
        c,_,_=self.buy(npc,quantity=5)['ok'];item=next(i for i in c['items'] if i['definition_id']==174)
        before=self.snapshot();self.assertIn('error',self.buy(npc,request_key='b'*32,target_wire_id=item['wire_id']));self.assertEqual(self.snapshot(),before)

    def test_healthy_and_invalid_use_nonconsuming_then_cure_refill_and_final_delete(self):
        npc=self.merchant();c,_,_=self.buy(npc,quantity=2)['ok'];item=next(i for i in c['items'] if i['definition_id']==174)
        before=self.snapshot();self.assertIn('error',self.cure(item['wire_id']));self.assertEqual(self.snapshot(),before)
        food=self.food();self.eat(food)
        for change in ({'owner':2},{'revision':-1},{'epoch_ms':999999}):
            before=self.snapshot();self.assertIn('error',self.cure(item['wire_id'],**change));self.assertEqual(self.snapshot(),before)
        before=self.snapshot();self.assertIn('error',self.cure(food));self.assertEqual(self.snapshot(),before)
        self.sql("CREATE TRIGGER abort_cure BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'cure'); END")
        before=self.snapshot();self.assertIn('error',self.cure(item['wire_id']));self.assertEqual(self.snapshot(),before)
        self.sql('DROP TRIGGER abort_cure')
        before=self.saved();c=self.cure(item['wire_id'])['ok']
        self.assertEqual((c['hp'],c['mp'],c['nutrition']['pp']),(before['hp'],before['mp'],before['nutrition']['pp']))
        self.assertFalse(c['nutrition']['food_poisoned'])
        self.assertEqual(self.sql('SELECT quantity FROM items WHERE wire_id=?',(item['wire_id'],)),[(1,)])
        before=self.snapshot();self.assertIn('error',self.cure(item['wire_id']));self.assertEqual(self.snapshot(),before)
        self.store(dict(op='move',owner=1,revision=c['revision'],wire_id=item['wire_id'],source=[0,item['slot']],destination=[2,19]))
        food=self.food(100000901);self.eat(food,1001000)
        c=self.cure(item['wire_id'],epoch_ms=1001000)['ok'];self.assertFalse(c['nutrition']['food_poisoned'])
        self.assertEqual(self.sql('SELECT * FROM items WHERE wire_id=?',(item['wire_id'],)),[])


class FoodMedicineWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=NutritionWorldTests.setUp
    sql=NutritionWorldTests.sql
    snapshot=NutritionWorldTests.snapshot
    ok=NutritionWorldTests.ok
    packet=NutritionWorldTests.packet
    tick=NutritionWorldTests.tick
    food=NutritionWorldTests.food
    store=campaign.CampaignWorldTests.store

    def running(self):return fireball.FireballTests.running(self,city.FLAGS)
    def npc_id(self,key):return self.sql('SELECT wire_id FROM npc_instances WHERE owner_id=1 AND npc_key=?',(key,))[0][0]
    def select(self,key=MEDICINE_KEY):
        c=self.state['character'];npc=self.npc_id('K07/pharmacist')
        opening=self.packet(target_action(2,npc,c['x'],c['y']))
        self.assertIn(MEDICINE_KEY.encode('cp949').hex(),''.join(opening['frames']))
        self.assertIn('포션 구입'.encode('cp949').hex(),''.join(opening['frames']))
        before=self.snapshot();body=self.packet(body_request(key));self.assertEqual(before,self.snapshot())
        return opening,body
    def buy(self):
        opening,body=self.select();request=intent_request(token_from_body(bytes.fromhex(''.join(body['frames']))))
        return request,self.packet(request)
    def use(self,item):
        c=self.state['character'];raw=cat_action(args=((5,item),))
        return self.packet(raw[:4]+struct.pack('<HH',c['x'],c['y'])+raw[8:])
    def goto_shop(self):
        self.ok('command',text='tp 2683 4701');self.packet(READY)

    def test_two_choice_purchase_wallet_retry_quick_use_and_last_delete(self):
        self.sql('UPDATE characters SET gold=1000');food=self.food()
        with self.running():
            self.use(food);self.goto_shop()
            request,out=self.buy();c=self.state['character'];self.assertEqual(c['gold'],950)
            self.assertIn(struct.pack('<I',950).hex(),''.join(out['frames']))
            item=next(i for i in c['items'] if i['definition_id']==174)
            before=self.snapshot();self.packet(request);self.assertEqual(before,self.snapshot())
            self.packet(struct.pack('<I',0x383))
            self.buy();self.packet(struct.pack('<I',0x383))
            item=next(i for i in self.state['character']['items'] if i['definition_id']==174)
            self.assertEqual(item['quantity'],2)
            self.packet(pickup(item,c['object_id']));self.packet(place(item,2,19,1))
            c=self.state['character'];out=self.use(item['wire_id']);wire=''.join(out['frames'])
            self.assertFalse(self.state['character']['nutrition']['food_poisoned'])
            positions=[wire.index(struct.pack('<IB',c['object_id'],kind).hex()) for kind in (0x20,0x39,0x1d)]
            self.assertEqual(positions,sorted(positions))
            self.assertEqual(self.state['character']['nutrition']['pp'],c['nutrition']['pp'])
            before=self.snapshot();self.use(item['wire_id']);self.assertEqual(self.snapshot(),before)
        food=self.food(100000901)
        with self.running():
            self.use(food);out=self.use(item['wire_id'])
            self.assertFalse(self.state['character']['nutrition']['food_poisoned'])
            self.assertNotIn(item['wire_id'],[i['wire_id'] for i in self.state['character']['items']])
            self.assertIn(struct.pack('<IBI',c['object_id'],0x22,item['wire_id']).hex(),''.join(out['frames']))
        with self.running():self.assertFalse(self.state['character']['nutrition']['food_poisoned'])

    def test_expired_closed_wrong_npc_and_shop_disabled_never_charge(self):
        self.sql('UPDATE characters SET gold=1000')
        with self.running():
            for change in ('close','travel','timeout'):
                self.goto_shop();_,body=self.select();request=intent_request(token_from_body(bytes.fromhex(''.join(body['frames']))))
                if change=='close':self.packet(struct.pack('<I',0x383))
                elif change=='travel':self.ok('command',text='home');self.packet(READY)
                else:self.tick(61)
                self.packet(request);self.assertEqual(self.sql('SELECT gold FROM characters'),[(1000,)])
                self.assertEqual(self.sql('SELECT count(*) FROM trade_receipts'),[(0,)])
            self.ok('command',text='home');self.packet(READY)
            self.packet(target_action(2,self.npc_id('K07/instructor')));before=self.snapshot()
            self.packet(body_request(MEDICINE_KEY));self.assertEqual(self.snapshot(),before)
        with fireball.FireballTests.running(self,(*campaign.FLAGS,'--native-dialogue')):
            self.goto_shop();c=self.state['character']
            opening=self.packet(target_action(2,self.npc_id('K07/pharmacist'),c['x'],c['y']))
            self.assertNotIn(MEDICINE_KEY.encode('cp949').hex(),''.join(opening['frames']))
            before=self.snapshot();self.packet(body_request(MEDICINE_KEY));self.assertEqual(self.snapshot(),before)

    def test_original_hp_mp_shop_remains_selectable(self):
        with self.running():
            self.goto_shop();_,body=self.select('포션 구입')
            self.assertIn(b'DoBuy();'.hex(),''.join(body['frames']))
            self.assertEqual(self.state['native']['phase'],'SHOP')

    def test_original_two_choice_menu_executes_medicine_intent(self):
        self.native_menu_contract()

    def native_menu_contract(self,key=MEDICINE_KEY,index=3):
        with self.running():
            self.goto_shop();opening,body=self.select(key)
            player=self.state['character']['object_id'];npc=self.npc_id('K07/pharmacist')
            with contextlib.chdir(ROOT),contextlib.redirect_stdout(io.StringIO()):
                scope=runpy.run_path(str(ROOT/'inspection/astra-native-economy/setevent_probe.py'))
            codec=scope['c'];arc=scope['ARC'];buf=scope['BUF']
            codec.put(scope['PLAYER']+0x48,player);codec.put(scope['PLAYER']+0x3cb0,npc)
            codec.put(0x533510,player);codec.put(scope['NPC']+0x48,npc)
            codec.call(0x4c2b00,0x58dd1c,[scope['NPC']])
            def dispatch(frames):
                for frame_hex in frames:
                    payload=bytes.fromhex(frame_hex)[9:]
                    codec.uc.mem_write(buf,payload)
                    codec.put(arc+0x14,1);codec.put(arc+0x24,buf);codec.put(arc+0x28,buf+len(payload))
                    codec.call(0x437350,0x58cc88,[arc,0x1203],instruction_limit=500000)
                    self.assertEqual(codec.get(arc+0x24),buf+len(payload))
            dispatch(opening['frames'])
            self.assertEqual(codec.get(scope['PLAYER']+0x3fa8),1)
            # #init/#close occupy0/1; potion is2, medicine is3, close is4.
            self.assertEqual(codec.call(0x413220,scope['NPC']+0x3f7c,[index,0,0,player,npc]),0)
            scope['order'].clear();dispatch(body['frames'])
            request=intent_request(self.state['native']['intent']['token'])
            self.assertEqual(scope['order'],[('wire',request.hex()),('exit383',)])
            self.assertEqual(codec.get(scope['PLAYER']+0x3fa8),0)


class NutritionProgressionTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=FoodMedicineWorldTests.sql
    snapshot=FoodMedicineWorldTests.snapshot
    ok=FoodMedicineWorldTests.ok
    packet=FoodMedicineWorldTests.packet
    tick=FoodMedicineWorldTests.tick
    running=FoodMedicineWorldTests.running
    npc_id=FoodMedicineWorldTests.npc_id
    select=FoodMedicineWorldTests.select
    buy=FoodMedicineWorldTests.buy
    use=FoodMedicineWorldTests.use
    goto_shop=FoodMedicineWorldTests.goto_shop

    def setUp(self):
        fireball.FireballTests.setUp(self)

    def test_hunt_loot_training_reward_foodborne_weakness_buy_cure_and_recover(self):
        """Real transactions/respawns; only position and elapsed time simulated.

        No injected gold, XP, food, medicine, disease, HP or monster generation.
        """
        from test_monster_ai import MonsterWorldTests
        pose=lambda x,y:MonsterWorldTests.pose(self,x,y)
        with self.running():
            self.assertEqual(self.sql('PRAGMA user_version'),[(12,)])
            self.assertEqual(self.state['character']['gold'],0)
            self.ok('command',text='talk instructor');self.ok('command',text='quest accept')
            self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])
            for generation in range(1,7):
                pose(3744,3696)
                for _ in range(100):
                    c=self.state['character']
                    if c['hp']>=c['base_levels'][3]*4:break
                    self.tick(10.01)
                else:self.fail('passive recovery did not finish')
                self.tick(8.01)
                target=next(t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01')
                self.assertEqual(target['generation'],generation)
                for _ in range(100):
                    pose(target['x']-32,target['y'])
                    self.ok('attack',target=target['wire_id']);self.tick(.76)
                    target=next((t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01'),None)
                    self.assertGreater(self.state['character']['hp'],0)
                    if target is None:break
                else:self.fail('melee could not finish chicken')
                drop=next(c for c in self.state['corpses'] if c['spawn_key']=='K07/fowl/01' and c['generation']==generation)
                item=dict(wire_id=drop['loot_wire_id'],definition_id=135,quantity=1)
                self.packet(struct.pack('<II',0x32c,drop['wire_id']))
                # Native bag destination0 uses slot0 as the auto-placement tag.
                self.packet(pickup(item,drop['wire_id']));self.packet(place(item,0,0,1))
                self.assertIn(item['wire_id'],[i['wire_id'] for i in self.state['character']['items']])
                pose(3744,3696);self.tick(.01)
                if generation==3:
                    self.ok('command',text='home');self.packet(READY)
                    talk=self.ok('command',text='talk instructor');turnin=self.ok('command',text='quest turnin')
                    self.assertEqual(self.state['character']['gold'],750,dict(character=self.state['character'],talk=talk['frames'],turnin=turnin['frames']))
                elif generation>3:
                    before=self.state['character']['nutrition']['pp'];self.use(item['wire_id'])
                    self.assertGreater(self.state['character']['nutrition']['pp'],before)
                    self.assertEqual(self.state['character']['nutrition']['food_poisoned'],generation==6)
            self.tick(8.01)
            target=next(t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01')
            pose(target['x']-32,target['y']);before=target['hp'];self.ok('attack',target=target['wire_id'])
            sick_damage=before-next(t['hp'] for t in self.state['targets'] if t['wire_id']==target['wire_id'])
            self.assertGreater(sick_damage,0)
            self.goto_shop();self.buy();self.packet(struct.pack('<I',0x383))
            c=self.state['character'];pill=next(i for i in c['items'] if i['definition_id']==174)
            self.assertEqual(c['gold'],700);self.use(pill['wire_id'])
            self.assertFalse(self.state['character']['nutrition']['food_poisoned'])
            self.assertEqual(self.state['character']['nutrition']['pp'],c['nutrition']['pp'])
            self.ok('command',text='home');self.packet(READY);self.tick(1)
            target=next(t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01')
            pose(target['x']-32,target['y']);before=target['hp'];self.ok('attack',target=target['wire_id'])
            recovered_damage=before-next(t['hp'] for t in self.state['targets'] if t['wire_id']==target['wire_id'])
            self.assertGreater(recovered_damage,sick_damage)
            saved=self.state['character']['nutrition']
        with self.running():self.assertEqual(self.state['character']['nutrition'],saved)


class NutritionTcpTests(unittest.TestCase):
    setUpClass=classmethod(tcp.RustServerTests.setUpClass.__func__)
    setUp=tcp.RustServerTests.setUp
    server=tcp.RustServerTests.server
    exchange=tcp.RustServerTests.exchange
    enter=tcp.RustServerTests.enter

    def test_medicine_purchase_unread_response_duplicate_cure_and_restart(self):
        self.exercise_medicine_tcp()

    def exercise_medicine_tcp(self,definition=174,price=50,key=MEDICINE_KEY):
        modern=definition!=174
        runtime_level=13 if modern else 9
        result=subprocess.run([str(self.binary),'migrate-ailment-store' if modern else 'migrate-nutrition-store','--save',str(self.path)],capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        with self.store.connect() as db:
            db.execute('UPDATE characters SET x=2683,y=4701,gold=1000')
            db.execute('UPDATE character_nutrition SET food_poisoned=?,pp=17',(int(not modern),))
            if modern:db.execute('INSERT INTO character_ailments VALUES(1,?,?,0)',(int(definition==175),int(definition==192)))
        status_query='SELECT pp,food_poisoned FROM character_nutrition' if not modern else 'SELECT pp,'+('typhoid' if definition==175 else 'poisoned')+' FROM character_nutrition JOIN character_ailments USING(owner_id)'
        def saved():
            with self.store.connect() as db:
                return (db.execute('SELECT gold FROM characters').fetchone()[0],
                    [tuple(r) for r in db.execute('SELECT wire_id,quantity FROM items WHERE definition_id=?',(definition,))],
                    tuple(db.execute(status_query).fetchone()),
                    db.execute('SELECT count(*) FROM trade_receipts').fetchone()[0])
        with self.server(level=runtime_level):
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock);self.enter(sock)
                with self.store.connect() as db:npc=db.execute("SELECT wire_id FROM npc_instances WHERE npc_key='K07/pharmacist'").fetchone()[0]
                self.exchange(sock,target_action(2,npc,2683,4701))
                replies=self.exchange(sock,body_request(key),fragmented=True)
                request=intent_request(token_from_body(b''.join(replies)))
                for byte in tcp.frame(b'#',request):sock.sendall(bytes([byte]))
                deadline=time.monotonic()+3
                while saved()[0]==1000 and time.monotonic()<deadline:time.sleep(.02)
                committed=saved();self.assertEqual((committed[0],committed[2],committed[3]),(1000-price,(17,1),1))
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(4096):pass
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock);self.enter(sock)
                self.exchange(sock,request);self.assertEqual(saved(),committed)
                raw=cat_action(args=((5,committed[1][0][0]),));cure=raw[:4]+struct.pack('<HH',2683,4701)+raw[8:]
                self.exchange(sock,cure,fragmented=True)
                cured=saved();self.assertEqual(cured,(1000-price,[],(17,0),1))
                self.exchange(sock,cure);self.assertEqual(saved(),cured)
        with self.server(level=runtime_level):
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock);self.enter(sock)
                self.exchange(sock,request);self.exchange(sock,cure);self.assertEqual(saved(),cured)

    def test_fragmented_use_unread_reply_duplicate_reconnect_and_restart(self):
        result=subprocess.run([str(self.binary),'migrate-nutrition-store','--save',str(self.path)],capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        with self.store.connect() as db:
            db.execute('UPDATE character_nutrition SET pp=0')
            db.execute('INSERT INTO items VALUES(100000900,1,135,1,0,2,0,NULL)')
            db.execute('INSERT INTO medicine_items VALUES(100000900,492,0)')
        def saved():
            with self.store.connect() as db:
                return (tuple(db.execute('SELECT pp,food_poisoned,last_meal_epoch_ms FROM character_nutrition').fetchone()),
                    db.execute('SELECT count(*) FROM items WHERE wire_id=100000900').fetchone()[0],
                    db.execute('SELECT count(*) FROM medicine_items').fetchone()[0])
        request=cat_action(args=((5,100000900),))
        with self.server(level=9):
            self.assertEqual(self.ready['startup']['migration']['to_version'],12)
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock);self.enter(sock)
                for byte in tcp.frame(b'#',request):sock.sendall(bytes([byte]))
                # Observe commitment without receiving/acknowledging its reply.
                deadline=time.monotonic()+3
                while saved()[1] and time.monotonic()<deadline:time.sleep(.02)
                committed=saved();self.assertEqual(committed[0][:2],(28,1));self.assertEqual(committed[1:],(0,0))
                sock.shutdown(socket.SHUT_WR)
                while sock.recv(4096):pass
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock)
                replies=self.enter(sock)
                self.assertTrue(any(struct.pack('<II',492,0) in blob for blob in replies))
                self.exchange(sock,request,fragmented=True)
                self.assertEqual(saved(),committed)
        with self.server(level=9):
            self.assertEqual(self.ready['startup']['migration']['from_version'],12)
            with socket.create_connection(self.address,timeout=3) as sock:
                tcp.receive(sock);sock.sendall(tcp.LOGIN);tcp.receive(sock);self.enter(sock)
                self.exchange(sock,request);self.assertEqual(saved(),committed)


if __name__=='__main__':unittest.main()
