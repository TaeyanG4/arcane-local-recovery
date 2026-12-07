"""Version 1.6.0: preserve native NPC selections across effect-only expiry."""
from contextlib import closing,contextmanager
import copy,json,os,socket,sqlite3,struct,subprocess,sys,tempfile,time,unittest
from pathlib import Path
import test_fireball as fireball
import test_dungeon_campaign as campaign
import test_monster_ai as monsters
import test_rescue_interaction as rescue
from test_native_menu import body_request,intent_request
from test_local_world import target_action
from test_rust_world import READY,pickup,place
from arcane.world_protocol import health,mana
from arcane.character_store import CharacterStore
from arcane.skill_rules import EXPERIENCE

ROOT=fireball.ROOT
FLAGS=('--native-dialogue','--native-shop','--native-sell','--native-potions','--deterministic-tokens')

class NativeRecoveryTests(unittest.TestCase):
    def test_original_getter_race_int_traits_hp_boundaries_match_rust(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared,NativeProtocolTests
        requests=[];expected=[]
        for race in (0,2,4,5,8,9,10):
            for intelligence in (1,5,6,11,12,17,98,99):
                ch=NativeProtocolTests().character();ch['appearance'][10]=race
                ch['appearance'][2]=intelligence;ch['mp']=0
                c,ch=prepared(ch);p=c.actor;maximum=c.call(0x4829d0,p)
                for traits in ((0,0),(2,0),(0,2),(2,2),(8,0),(0,8),(8,2)):
                    c.put(p+0x4548,traits[0],1);c.put(p+0x4549,traits[1],1)
                    for hp in sorted({0,maximum//5-1,maximum//5,maximum//4,maximum}):
                        c.put(p+0x66,hp,2)
                        requests.append(dict(op='recovery_rules',intelligence=intelligence,traits=traits,hp=hp,max_hp=maximum))
                        expected.append({'ok':{'mp':c.call(0x482bd0,p)}})
                        self.assertEqual(c.get(p+0x4500),0)
        binary=ROOT/'arcane/rust/target/debug/arcane-compat.exe'
        result=subprocess.run([str(binary)],input=''.join(json.dumps(r)+'\n' for r in requests),
            text=True,encoding='utf-8',capture_output=True,timeout=15,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
        actual=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(actual),1960)
        for row,a,b in zip(requests,actual,expected):self.assertEqual(a,b,row)

    def test_original_hp_pp_getters_match_current_stats_and_fast_recovery(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared,NativeProtocolTests
        rows=[];expected=[]
        for race in (0,2,4,5,8,9,10):
            for stamina in (1,4,5,9,10,18,98,99):
                ch=NativeProtocolTests().character();ch['appearance'][10]=race
                ch['appearance'][3]=stamina;c,ch=prepared(ch);p=c.actor
                for traits in ((0,0),(1,0),(0,1),(1,1),(1,2),(2,1)):
                    c.put(p+0x4548,traits[0],1);c.put(p+0x4549,traits[1],1)
                    rows.append(dict(op='physical_recovery_rules',stamina=stamina,traits=traits,
                        strength=c.call(0x4831a0,p),dexterity=c.call(0x483210,p)))
                    expected.append({'ok':dict(hp=c.call(0x482b30,p),pp=c.call(0x482ca0,p))})
        for strength in (1,19,20,21,39,40,98,99):
            for dexterity in (1,6,7,12,13,19,20,99):
                ch=NativeProtocolTests().character();ch['appearance'][:2]=[strength,dexterity]
                c,ch=prepared(ch);p=c.actor
                rows.append(dict(op='physical_recovery_rules',stamina=18,traits=(0,0),
                    strength=strength,dexterity=dexterity))
                expected.append({'ok':dict(hp=c.call(0x482b30,p),pp=c.call(0x482ca0,p))})
        result=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],
            input=''.join(json.dumps(r)+'\n' for r in rows),text=True,encoding='utf-8',
            capture_output=True,timeout=15,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
        actual=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(actual),400)
        for r,a,e in zip(rows,actual,expected):self.assertEqual(a,e,r)

class RecoveryWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=monsters.MonsterWorldTests.pose
    open_npc=rescue.PassiveRecoveryMenuTests.open_npc
    def setUp(self):
        fireball.FireballTests.setUp(self)
        result=subprocess.run([str(campaign.SERVER),'migrate-caster-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.sql('UPDATE characters SET hp=50,mp=0,battle_mode=0,x=4208,y=3696')
    @contextmanager
    def running(self,flags=FLAGS):
        with fireball.FireballTests.running(self,flags):yield

    def test_atomic_hp_mp_tick_cap_noop_lag_and_reconnect(self):
        with self.running():
            before=copy.deepcopy(self.state['character']);self.tick(8.98)
            self.assertEqual(self.state['character'],before)
            out=self.tick(.02);c=self.state['character']
            self.assertEqual((c['hp'],c['mp'],c['revision']),(54,3,before['revision']+1))
            data=b''.join(bytes.fromhex(r) for r in out['frames'])
            self.assertIn(health(c['object_id'],54),data);self.assertIn(mana(c['object_id'],3),data)
            self.tick(1000);self.assertEqual((self.state['character']['hp'],self.state['character']['mp']),(58,6))
            self.tick(.01);self.assertEqual(self.state['character']['mp'],6)
            persisted=copy.deepcopy(self.state['character'])
        self.now+=86400
        with self.running():
            self.assertEqual(self.state['character']['mp'],6)
            self.tick(8.98);self.assertEqual(self.state['character']['mp'],6)
            self.tick(.02);self.assertEqual(self.state['character']['mp'],9)
        self.sql('UPDATE characters SET hp=108,mp=50')
        with self.running():
            out=self.tick(10.01);self.assertEqual(self.state['character']['mp'],51)
            self.assertNotIn(health(self.state['character']['object_id'],108),b''.join(bytes.fromhex(r) for r in out['frames']))
            before=self.snapshot();self.tick(1000);self.assertEqual(self.snapshot(),before)

    def test_failed_recovery_rolls_back_both_resources_and_retries_one_tick(self):
        with self.running():
            self.sql("CREATE TRIGGER fail_rest AFTER UPDATE OF mp ON characters BEGIN SELECT RAISE(ABORT,'rest'); END")
            before=self.snapshot();state=copy.deepcopy(self.state['character']);self.now+=10
            self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.state['character'],state)
            self.sql('DROP TRIGGER fail_rest');self.tick(.01)
            self.assertEqual((self.state['character']['hp'],self.state['character']['mp']),(54,3))
            self.tick(.01);self.assertEqual(self.state['character']['mp'],3)

    def test_trait_bonus_uses_current_saved_traits_and_pre_heal_hp(self):
        for traits,hp,gain in (((2,0),50,8),((0,2),50,8),((2,2),50,8),((8,2),50,8),
                ((8,0),20,8),((0,8),21,3)):
            appearance=list(self.character['appearance']);appearance[8:10]=traits
            self.sql('UPDATE characters SET appearance=?,hp=?,mp=0',(json.dumps(appearance),hp))
            with self.running():
                self.tick(10.01)
                self.assertEqual((self.state['character']['hp'],self.state['character']['mp']),(hp+4,gain))

    def test_native_quest_reading_preserves_token_then_both_resources_resume(self):
        with self.running():
            self.open_npc('K07/instructor');self.packet(body_request(self.state['native']['action_key']))
            request=intent_request(self.state['native']['intent']['token']);revision=self.state['character']['revision']
            self.tick(10.01)
            self.assertEqual(self.state['native']['state'],'OPEN')
            self.assertEqual((self.state['character']['mp'],self.state['character']['revision']),(0,revision))
            self.packet(request);self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])
            self.tick(.01);self.assertEqual((self.state['character']['hp'],self.state['character']['mp']),(54,3))
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)

    def test_native_shop_quote_preserved_during_rest(self):
        from test_native_shop import buy_wire
        self.sql('UPDATE characters SET gold=500,x=2683,y=4701')
        with self.running():
            npc=self.open_npc('K07/pharmacist');self.packet(body_request('포션 구입'))
            self.packet(struct.pack('<II',0x32c,npc));quote=copy.deepcopy(self.state['shop'])
            self.tick(10.01);self.assertEqual(self.state['shop'],quote)
            self.assertEqual(self.state['character']['mp'],0)
            request=buy_wire(quote['magic_offer']['stock_wire_id'],1,npc,definition=193)
            self.packet(request);self.assertEqual(self.state['character']['gold'],465)
            self.packet(struct.pack('<I',0x383));self.tick(.01)
            self.assertEqual(self.state['character']['mp'],3)

    def test_bag_cursor_and_chat_quote_defer_recovery_without_backlog(self):
        with self.running():
            c=self.state['character'];item=next(i for i in c['items'] if i['definition_id']==191)
            self.packet(pickup(item,c['object_id']));before=self.snapshot();self.tick(30)
            self.assertEqual(self.snapshot(),before);self.assertIsNotNone(self.state['held_item'])
            self.packet(place(item,item['container'],item['slot'],item['container']))
            self.tick(.01);self.assertEqual(self.state['character']['mp'],3)
            self.ok('command',text='talk instructor');before=self.state['character']['revision']
            self.tick(10.01);self.assertEqual(self.state['character']['revision'],before)
            self.tick(31);self.assertEqual(self.state['character']['mp'],6)

    def test_medical_windup_at_recovery_deadline_is_not_cancelled(self):
        from test_medicine import cat_action
        self.sql('UPDATE knowledge_progress SET experience=100 WHERE knowledge_id=11')
        with self.running():
            self.now+=8.8;c=self.state['character']
            self.packet(cat_action(args=((7,1200),)))
            self.assertEqual(self.state.get('medicine_cast'),1200)
            self.tick(.3);self.assertEqual(self.state.get('medicine_cast'),1200)
            self.assertEqual((self.state['character']['hp'],self.state['character']['mp']),(50,0))
            self.tick(.701);self.assertNotIn('medicine_cast',self.state)
            self.assertIn('1200',self.state['client_effects'])
            self.assertEqual(self.state['character']['knowledge_xp'][11],100)

    def test_casting_resets_quiet_window_then_can_cast_after_natural_refill(self):
        self.sql('UPDATE characters SET mp=10,battle_mode=1')
        with self.running():
            self.now+=9;self.packet(fireball.action(self.target['wire_id']))
            self.assertEqual(self.state['casting_target'],self.target['wire_id'])
            self.tick(.661);self.assertEqual(self.state['character']['mp'],0)
            self.tick(2);self.pose(3744,3696);self.tick(6)
            self.assertEqual(self.state['character']['mp'],0)
            for _ in range(4):self.tick(10.01)
            self.assertEqual(self.state['character']['mp'],12)
            self.pose(4208,3696);self.packet(fireball.action(self.target['wire_id']))
            self.assertEqual(self.state['casting_target'],self.target['wire_id'])
            self.tick(.661);self.assertEqual(self.state['character']['mp'],2)

    def test_pp_only_recovery_emits_resource_and_caps_without_changing_hp_mp(self):
        self.sql('UPDATE characters SET hp=108,mp=51')
        self.sql('UPDATE character_nutrition SET pp=0')
        with self.running():
            before=self.state['character'];out=self.tick(10.01);c=self.state['character']
            self.assertEqual((c['hp'],c['mp'],c['nutrition']['pp'],c['revision']),
                (108,51,4,before['revision']+1))
            raw=b''.join(bytes.fromhex(r) for r in out['frames'])
            self.assertIn(struct.pack('<IBBh',c['object_id'],0x19,37,4),raw)
            self.assertNotIn(health(c['object_id'],108),raw)
            self.assertNotIn(mana(c['object_id'],51),raw)
            for _ in range(15):self.tick(10.01)
            self.assertEqual(self.state['character']['nutrition']['pp'],63)
            before=self.snapshot();self.tick(1000);self.assertEqual(self.snapshot(),before)
        with self.running():
            self.assertEqual(self.state['character']['nutrition']['pp'],63)

    def test_pp_write_and_late_revision_failure_roll_back_all_three_resources(self):
        self.sql('UPDATE character_nutrition SET pp=0')
        with self.running():
            for table,column in (('character_nutrition','pp'),('characters','revision')):
                self.sql("CREATE TRIGGER fail_three AFTER UPDATE OF "+column+" ON "+table+
                    " BEGIN SELECT RAISE(ABORT,'three'); END")
                before=self.snapshot();state=copy.deepcopy(self.state['character']);self.now+=10.01
                self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
                self.assertEqual(self.state['character'],state);self.sql('DROP TRIGGER fail_three')
            revision=self.state['character']['revision'];self.tick(.01);c=self.state['character']
            self.assertEqual((c['hp'],c['mp'],c['nutrition']['pp'],c['revision']),(54,3,4,revision+1))
            before=self.snapshot();self.tick(.01);self.assertEqual(self.snapshot(),before)

    def test_fast_recovery_trait_uses_saved_stamina_and_never_stacks(self):
        for traits,gain in (((0,0),4),((1,0),9),((0,1),9),((1,1),9),((1,2),9)):
            appearance=list(self.character['appearance']);appearance[8:10]=traits
            self.sql('UPDATE characters SET appearance=?,hp=50,mp=0',(json.dumps(appearance),))
            with self.running():
                self.tick(10.01);self.assertEqual(self.state['character']['hp'],50+gain)

    def test_current_soul_stats_change_pp_rate_and_expiration_clamps(self):
        for ability in (1270,1272):
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'ACTIVE',1000000,1030000,1000000)",(ability,))
        self.sql('UPDATE character_nutrition SET pp=0')
        with self.running():
            self.tick(10.01);self.assertEqual(self.state['character']['nutrition']['pp'],5)
            self.tick(10.01);self.assertEqual(self.state['character']['nutrition']['pp'],10)
            self.tick(10.01);self.assertEqual(self.state['character']['nutrition']['pp'],14)
            self.assertFalse(self.state['character']['active_effects'])
        self.sql("UPDATE ability_effects SET state='ACTIVE',cast_at_epoch_ms=1040000,expires_at_epoch_ms=1070000,last_seen_epoch_ms=1040000")
        self.sql('UPDATE character_nutrition SET pp=88');self.now=140
        with self.running():
            self.tick(31);self.assertEqual(self.state['character']['nutrition']['pp'],63)

    def test_food_still_refills_immediately_and_rest_never_cures_food_poisoning(self):
        import test_medicine as medicine
        from test_cat_soul import cat_action
        item=medicine.MedicineStoreTests.food(self,germ=None)
        self.sql('UPDATE character_nutrition SET pp=0,food_poisoned=1')
        with self.running():
            self.tick(10.01);c=self.state['character']
            self.assertEqual(c['nutrition'],dict(pp=4,food_poisoned=True))
            self.assertIn(item,[i['wire_id'] for i in c['items']])
            hp,mp=c['hp'],c['mp']
            self.packet(cat_action(args=((5,item),)));c=self.state['character']
            self.assertEqual(c['nutrition'],dict(pp=32,food_poisoned=True))
            self.assertEqual((c['hp'],c['mp']),(hp,mp))
            self.assertNotIn(item,[i['wire_id'] for i in c['items']])
            self.tick(10.01);self.assertEqual(self.state['character']['nutrition'],dict(pp=36,food_poisoned=True))

class MageProgressionTests(unittest.TestCase):
    knowledge=3
    ability=1040
    race=5
    extra_flags=()
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=monsters.MonsterWorldTests.pose
    running=RecoveryWorldTests.running
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'mage.sqlite3'
        store=CharacterStore(self.path)
        # Legitimate character creation: total initial stats50, race5, no traits.
        appearance=[11,11,17,11,0,9,19,4,0,0,self.race,37,39]
        self.character=store.claim_grant(store.create(0,'마법수련',appearance)['id'])
        result=subprocess.run([str(campaign.SERVER),'migrate-caster-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr);self.now=100.0

    def test_initial_magic_one_to_two_through_hunting_rest_loot_and_reload(self):
        import test_caster_hunting as casters
        # Position/time are simulated; no HP, MP, XP, gold, item or kill injection.
        casts=kills=rest_ticks=0
        with self.running((*casters.FLAGS,*self.extra_flags)):
            self.assertEqual(self.state['character']['knowledge_xp'][self.knowledge],100)
            self.assertEqual(self.state['character']['gold'],0)
            while self.state['character']['knowledge_xp'][self.knowledge]<EXPERIENCE[2]:
                self.assertLess(casts,80)
                self.pose(3744,3696)
                for _ in range(30):
                    c=self.state['character']
                    if c['hp']>=c['base_levels'][3]*4 and c['mp']>=10:break
                    self.tick(10.01);rest_ticks+=1
                else:self.fail('normal HP/MP recovery stopped')
                for _ in range(5):
                    target=next((t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01'),None)
                    if target:break
                    self.tick(10.01);rest_ticks+=1
                self.assertIsNotNone(target)
                self.pose(target['x']-128,target['y']);c=self.state['character']
                xp,mp=c['knowledge_xp'][self.knowledge],c['mp']
                self.packet(fireball.action(target['wire_id'],c['x'],c['y']).replace(struct.pack('<H',1040),struct.pack('<H',self.ability)))
                self.assertEqual(self.state['casting_target'],target['wire_id'])
                for _ in range(25):self.tick(.066)
                self.assertEqual(self.state['character']['knowledge_xp'][self.knowledge],xp+1)
                self.assertEqual(self.state['character']['mp'],mp-10);casts+=1
                self.assertTrue(self.state['ready']);self.assertEqual(self.state['character']['map'],'K07')
                self.assertGreater(self.state['character']['hp'],0)
                drop=next((d for d in self.state['corpses'] if d['spawn_key']=='K07/fowl/01'
                    and d['generation']==target['generation'] and d['loot_state']=='pending'),None)
                if drop:
                    self.pose(drop['x'],drop['y']);item=dict(wire_id=drop['loot_wire_id'],definition_id=135,quantity=1)
                    self.packet(struct.pack('<II',0x32c,drop['wire_id']))
                    self.packet(pickup(item,drop['wire_id']));self.packet(place(item,0,0,1))
                    self.assertIn(item['wire_id'],[i['wire_id'] for i in self.state['character']['items']]);kills+=1
            self.assertEqual(casts,70);self.assertGreater(kills,10);self.assertGreater(rest_ticks,100)
            saved=copy.deepcopy(self.state['character'])
            for k in (3,13):
                if k!=self.knowledge:self.assertEqual(saved['knowledge_xp'][k],100)
            self.assertEqual(saved['knowledge_xp'][self.knowledge],170)
            self.assertEqual(saved['kills'],kills)
            self.assertEqual(sum(i['definition_id']==135 for i in saved['items']),kills)
            print('Normal mage progression:',json.dumps(dict(casts=casts,kills=kills,rest_ticks=rest_ticks,
                xp=saved['knowledge_xp'][self.knowledge],gold=saved['gold'],simulated_seconds=round(self.now-100,2))),flush=True)
        with self.running((*casters.FLAGS,*self.extra_flags)):
            c=self.state['character']
            for key in ('knowledge_xp','base_points','mp','hp','gold','kills','items'):self.assertEqual(c[key],saved[key],key)

import test_rust_server as tcp
from test_rust_store import receive,LOGIN

class RecoveryTcpTests(unittest.TestCase):
    setUpClass=classmethod(tcp.RustServerTests.setUpClass.__func__)
    setUp=tcp.RustServerTests.setUp
    server=tcp.RustServerTests.server
    exchange=tcp.RustServerTests.exchange
    enter=tcp.RustServerTests.enter
    snapshot=tcp.RustServerTests.snapshot
    @contextmanager
    def connected(self):
        with socket.create_connection(self.address,timeout=3) as sock:
            receive(sock);sock.sendall(LOGIN);receive(sock);yield sock
    def values(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT hp,mp,revision FROM characters WHERE slot=0').fetchone()
    def pp(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT pp FROM character_nutrition WHERE owner_id=1').fetchone()[0]
    def wait_for_mana(self,sock,value):
        sock.settimeout(13)
        needle=mana(self.character['object_id'],value)
        for _ in range(12):
            data=receive(sock)
            if needle in data:return data
        self.fail('passive recovery did not emit MP')
    def test_unsolicited_recovery_persists_disconnect_and_restart_without_free_tick(self):
        with self.store.connect() as db:db.execute('UPDATE characters SET hp=50,mp=0')
        with self.server(level=15):
            with self.connected() as sock:
                self.enter(sock);before=self.values();raw=self.wait_for_mana(sock,3)
                self.assertIn(health(self.character['object_id'],54),raw)
                self.assertEqual(self.values(),(54,3,before[2]+1))
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,fragmented=True)
                self.assertEqual(self.values(),(54,3,before[2]+1))
        with self.server(level=15),self.connected() as sock:
            self.enter(sock);self.assertEqual(self.values(),(54,3,before[2]+1))
            self.wait_for_mana(sock,6);self.assertEqual(self.values(),(58,6,before[2]+2))

    def test_reading_native_menu_for_ten_seconds_keeps_acceptance_usable(self):
        with self.store.connect() as db:db.execute('UPDATE characters SET hp=50,mp=0')
        with self.server(level=15),self.connected() as sock:
            self.enter(sock)
            with closing(sqlite3.connect(self.path)) as db:
                npc=db.execute("SELECT wire_id FROM npc_instances WHERE npc_key='K07/instructor'").fetchone()[0]
            self.exchange(sock,target_action(2,npc))
            body=self.exchange(sock,body_request('임무 수락'))
            request=intent_request(tcp.token_from_body(b''.join(body)));before=self.values()
            time.sleep(10.1);self.exchange(sock)
            self.assertEqual(self.values(),before)
            replies=self.exchange(sock,request,struct.pack('<I',0x383),fragmented=True)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute('SELECT state FROM quest_progress').fetchall(),[('active',)])
            if self.values()[1]==0:self.wait_for_mana(sock,3)
            self.assertEqual(self.values()[:2],(54,3))
            before=self.snapshot();self.exchange(sock,request,fragmented=True);self.assertEqual(self.snapshot(),before)

    def test_failed_timer_write_disconnects_and_preserves_resources_for_retry(self):
        with self.store.connect() as db:db.execute('UPDATE characters SET hp=50,mp=0')
        with self.server(level=15):
            with self.connected() as sock:
                self.enter(sock)
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute("CREATE TRIGGER reject_passive AFTER UPDATE OF mp ON characters BEGIN SELECT RAISE(ABORT,'passive'); END")
                    db.commit()
                before=self.values();sock.settimeout(13)
                # No response is published before the failed transaction.
                self.assertEqual(sock.recv(1),b'');self.assertEqual(self.values(),before)
            with closing(sqlite3.connect(self.path)) as db:
                db.execute('DROP TRIGGER reject_passive');db.commit()
            with self.connected() as sock:
                self.enter(sock);self.assertEqual(self.values(),before)
                self.wait_for_mana(sock,3);self.assertEqual(self.values(),(54,3,before[2]+1))

    def test_pp_only_timer_sends_without_incoming_packets_and_persists(self):
        # Migrate the temporary fixture before server start, never an actual save.
        result=subprocess.run([str(self.binary),'migrate-caster-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE characters SET hp=108,mp=51')
            db.execute('UPDATE character_nutrition SET pp=0');db.commit()
        with self.server(level=15),self.connected() as sock:
            self.enter(sock);before=self.values();sock.settimeout(13)
            needle=struct.pack('<IBBh',self.character['object_id'],0x19,37,4)
            for _ in range(12):
                if needle in receive(sock):break
            else:self.fail('PP-only passive update absent')
            self.assertEqual(self.pp(),4);self.assertEqual(self.values(),(108,51,before[2]+1))
        with self.server(level=15),self.connected() as sock:
            self.enter(sock);self.assertEqual(self.pp(),4)

class EffectExpiryTcpTests(unittest.TestCase):
    setUpClass=RecoveryTcpTests.__dict__['setUpClass']
    setUp=RecoveryTcpTests.setUp
    server=RecoveryTcpTests.server
    connected=RecoveryTcpTests.connected
    exchange=RecoveryTcpTests.exchange
    enter=RecoveryTcpTests.enter
    snapshot=RecoveryTcpTests.snapshot
    sql=RecoveryWorldTests.sql
    def test_unsolicited_effect_expiry_keeps_issued_quest_and_replay_single(self):
        with self.server(level=15):
            # A valid minute-long effect with four seconds remaining; no game save.
            now=int(time.time()*1000);deadline=now+4000
            self.sql("INSERT INTO ability_effects VALUES(1,1332,1,'ACTIVE',?,?,?)",(deadline-60000,deadline,now))
            with self.connected() as sock:
                self.enter(sock)
                npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/instructor'")[0][0]
                self.exchange(sock,target_action(2,npc))
                body=self.exchange(sock,body_request('임무 수락'))
                request=intent_request(tcp.token_from_body(b''.join(body)))
                marker=struct.pack('<IBII',self.character['object_id'],0x1d,1332,self.character['object_id'])
                raw=b'';sock.settimeout(7)
                for _ in range(16):
                    raw+=receive(sock)
                    if marker in raw:break
                self.assertIn(marker,raw)
                self.assertEqual(self.sql("SELECT state FROM ability_effects WHERE ability_id=1332"),[('EXPIRED',)])
                self.exchange(sock,request,struct.pack('<I',0x383),fragmented=True)
                self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])
                before=self.snapshot();self.exchange(sock,request,fragmented=True);self.assertEqual(self.snapshot(),before)
        with self.server(level=15),self.connected() as sock:
            self.enter(sock)
            before=self.snapshot();self.exchange(sock,request,fragmented=True);self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])


class EffectExpiryMenuTests(unittest.TestCase):
    setUpClass=RecoveryWorldTests.__dict__['setUpClass']
    sql=RecoveryWorldTests.sql
    snapshot=RecoveryWorldTests.snapshot
    ok=RecoveryWorldTests.ok
    packet=RecoveryWorldTests.packet
    tick=RecoveryWorldTests.tick
    open_npc=RecoveryWorldTests.open_npc
    def setUp(self):
        RecoveryWorldTests.setUp(self)
        p=subprocess.run([str(campaign.SERVER),'migrate-meditation-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode,0,p.stderr)
        durations={1020:180000,1021:30000,1044:30000,1046:30000,1200:60000,
            1270:30000,1271:120000,1272:30000,1273:120000,1332:60000}
        for ability,duration in durations.items():
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'ACTIVE',?,1010000,1000000)",(ability,1010000-duration))
    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self,('--meditation',*FLAGS)):yield
    def expires(self):return self.tick(9.01)
    def test_issued_quest_survives_all_effects_expiring_and_old_replay_stays_single(self):
        with self.running():
            self.open_npc('K07/instructor');self.packet(body_request(self.state['native']['action_key']))
            before=copy.deepcopy(self.state['native']);request=intent_request(before['intent']['token'])
            out=self.expires()
            self.assertEqual(self.sql("SELECT COUNT(*) FROM ability_effects WHERE state='ACTIVE'"),[(0,)])
            self.assertEqual(self.state['native']['state'],'OPEN')
            self.assertEqual(self.state['native']['intent']['token'],before['intent']['token'])
            self.assertEqual(self.state['native']['expires'],before['expires'])
            self.assertEqual(self.state['native']['intent']['expires'],before['intent']['expires'])
            raw=b''.join(bytes.fromhex(f) for f in out['frames'])
            for ability in (1270,1272,1200,1046,1044,1020,1271,1021,1273,1332):
                self.assertIn(struct.pack('<IBII',self.character['object_id'],0x1d,ability,self.character['object_id']),raw)
            self.packet(request);self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
    def test_menu_body_can_be_requested_after_expiry(self):
        with self.running():
            self.open_npc('K07/instructor');before=copy.deepcopy(self.state['native'])
            self.expires();self.assertEqual(self.state['native']['state'],'OPEN')
            self.packet(body_request(before['action_key']))
            self.packet(intent_request(self.state['native']['intent']['token']))
            self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])
    def test_potion_quote_pending_or_issued_keeps_price_and_deadline(self):
        from test_native_shop import buy_wire
        for pending in (True,False):
            with self.subTest(pending=pending):
                self.setUp();self.sql('UPDATE characters SET gold=500,x=2683,y=4701')
                with self.running():
                    npc=self.open_npc('K07/pharmacist');self.packet(body_request('포션 구입'))
                    if not pending:self.packet(struct.pack('<II',0x32c,npc))
                    old=copy.deepcopy(self.state['shop']);self.expires()
                    self.assertEqual(self.state['native']['state'],'OPEN')
                    self.assertEqual(self.state['shop']['state'],old['state'])
                    self.assertEqual(self.state['shop']['epoch'],old['epoch'])
                    self.assertEqual(self.state['shop']['expires'],old['expires'])
                    if pending:self.packet(struct.pack('<II',0x32c,npc))
                    quote=self.state['shop'];offer=quote['magic_offer']
                    request=buy_wire(offer['stock_wire_id'],2,npc,definition=193)
                    self.packet(request);self.assertEqual(self.state['character']['gold'],430)
                    before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
    def test_expiry_does_not_refresh_menu_deadline_or_rescue_a_stale_snapshot(self):
        for mutate in (False,True):
            with self.subTest(mutate=mutate):
                self.setUp()
                with self.running():
                    self.open_npc('K07/instructor');self.packet(body_request(self.state['native']['action_key']))
                    request=intent_request(self.state['native']['intent']['token'])
                    if mutate:self.sql('UPDATE characters SET gold=99')
                    self.tick(9.01 if mutate else 40)
                    self.assertEqual(self.state['native']['state'],'CLOSING')
                    self.packet(request);self.assertEqual(self.sql('SELECT state FROM quest_progress'),[])
    def test_partial_then_second_expiry_preserves_same_quest_token(self):
        self.sql('UPDATE ability_effects SET cast_at_epoch_ms=960000,expires_at_epoch_ms=1020000 WHERE ability_id=1332')
        with self.running():
            self.open_npc('K07/instructor');self.packet(body_request(self.state['native']['action_key']))
            old=copy.deepcopy(self.state['native'])
            self.expires();self.assertEqual(self.state['native']['state'],'OPEN')
            self.assertEqual([r[0] for r in self.sql("SELECT ability_id FROM ability_effects WHERE state='ACTIVE'")],[1332])
            self.tick(10.01);self.assertEqual(self.state['native']['state'],'OPEN')
            self.assertEqual(self.state['native']['intent']['token'],old['intent']['token'])
            self.assertEqual(self.state['native']['expires'],old['expires'])
            self.packet(intent_request(old['intent']['token']))
            self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])
    def test_sale_keeps_eligible_item_and_commit_after_effect_expiry(self):
        from test_native_sell import sell_wire
        self.sql("UPDATE characters SET gold=500,x=2956,y=1426")
        self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(140000999,1,135,1,0,2,0,'effect-sale')")
        with self.running():
            npc=self.open_npc('K07/food');self.packet(body_request('닭고기 판매'));self.packet(struct.pack('<II',0x32c,npc))
            old=copy.deepcopy(self.state['shop']);self.assertIn('140000999',old['eligible'])
            self.expires();self.assertEqual(self.state['native']['state'],'OPEN')
            self.assertEqual(self.state['shop']['eligible'],old['eligible'])
            self.assertEqual(self.state['shop']['expires'],old['expires'])
            request=sell_wire(140000999,old['epoch'],npc)
            self.packet(request);self.assertEqual(self.state['character']['gold'],508)
            self.assertEqual(self.sql('SELECT wire_id FROM items WHERE wire_id=140000999'),[])
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
    def test_real_mutations_and_backwards_clock_never_keep_quest_intent(self):
        changes=("UPDATE characters SET hp=49","UPDATE characters SET x=x+1",
            "UPDATE characters SET battle_mode=1",
            "UPDATE items SET origin_key='changed' WHERE definition_id=803",
            "UPDATE items SET slot=3 WHERE definition_id=803",
            "UPDATE knowledge_progress SET experience=experience+1 WHERE knowledge_id=17")
        for statement in (*changes,None):
            with self.subTest(statement=statement):
                self.setUp()
                with self.running():
                    self.open_npc('K07/instructor');self.packet(body_request(self.state['native']['action_key']))
                    request=intent_request(self.state['native']['intent']['token'])
                    if statement:
                        self.sql(statement);self.expires()
                    else:self.ok('tick',epoch_ms=999999)
                    self.assertEqual(self.state['native']['state'],'CLOSING')
                    self.packet(request);self.assertEqual(self.sql('SELECT state FROM quest_progress'),[])

    def test_failed_expiry_leaves_original_intent_then_retry_preserves_it(self):
        with self.running():
            self.open_npc('K07/instructor');self.packet(body_request(self.state['native']['action_key']))
            context=copy.deepcopy(self.state['native']);before=self.snapshot()
            self.sql("CREATE TRIGGER fail_expiry BEFORE UPDATE OF state ON ability_effects BEGIN SELECT RAISE(ABORT,'expiry'); END")
            self.now+=9.01;self.assertIn('error',self.request('tick'))
            self.assertEqual(self.state['native'],context)
            self.assertEqual(self.sql("SELECT COUNT(*) FROM ability_effects WHERE state='ACTIVE'"),[(10,)])
            self.sql('DROP TRIGGER fail_expiry');self.tick(.01)
            self.assertEqual(self.state['native']['state'],'OPEN')
            self.packet(intent_request(context['intent']['token']))
            self.assertEqual(self.sql('SELECT state FROM quest_progress'),[('active',)])

if __name__=='__main__':unittest.main()
