"""Version 1.1.0: exact first-READY tribe rebind, expiry and full buff coexistence."""
from contextlib import closing,contextmanager
import copy,json,sqlite3,struct,subprocess,sys,time,unittest
import test_fireball as fireball
import test_rust_migration as migration
import test_mana_recovery as recovery
from test_cat_soul import cat_action
from test_rust_world import READY
from arcane.skill_rules import EXPERIENCE
from arcane.arcane_protocol import frame

ROOT=fireball.ROOT
SERVER=ROOT/'arcane/rust/target/debug/arcane-server.exe'
ABILITY=1332

class MeditationNativeTests(unittest.TestCase):
    def test_original_recovery_and_knowledge_growth_match_rust(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared,NativeProtocolTests,effect_event,event,base_points
        rows=[];expected=[]
        for race in range(11):
            for traits in ((0,0),(1,2),(8,1)):
                ch=NativeProtocolTests().character();ch['appearance'][10]=race
                ch['appearance'][8:10]=traits;ch['hp']=1;ch['mp']=0
                ch['knowledge_xp']=[EXPERIENCE[1]]*21;ch['knowledge_xp'][17]=EXPERIENCE[21]
                c,ch=prepared(ch,recovery_notice=True);p=c.actor
                c.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1c,ABILITY)])
                points=list(map(int,base_points(c)))
                row=dict(op='meditation_rules',stamina=18,intelligence=17,traits=traits,
                    race=race,hp=1,max_hp=c.call(0x4829d0,p),points=points)
                hp,mp=c.call(0x482b30,p),c.call(0x482bd0,p)
                c.dispatch(ch['object_id'],[event(ch['object_id'],0x59,struct.pack('<BI',17,EXPERIENCE[22]))])
                rows.append(row);expected.append(dict(ok=dict(hp=hp,mp=mp,growth=list(map(int,base_points(c))))))
        for stats in ([90,90,90,80],[99,99,99,53],[5,5,5,5]):
            ch=NativeProtocolTests().character();ch['appearance'][:4]=stats
            ch['knowledge_xp']=[EXPERIENCE[1]]*21;ch['knowledge_xp'][17]=EXPERIENCE[21]
            ch['hp']=1;c,ch=prepared(ch,recovery_notice=True);p=c.actor
            c.dispatch(ch['object_id'],[effect_event(ch['object_id'],0x1c,ABILITY)])
            row=dict(op='meditation_rules',stamina=stats[3],intelligence=stats[2],traits=(0,0),
                race=0,hp=1,max_hp=c.call(0x4829d0,p),points=list(map(int,base_points(c))))
            hp,mp=c.call(0x482b30,p),c.call(0x482bd0,p)
            c.dispatch(ch['object_id'],[event(ch['object_id'],0x59,struct.pack('<BI',17,EXPERIENCE[22]))])
            rows.append(row);expected.append(dict(ok=dict(hp=hp,mp=mp,growth=list(map(int,base_points(c))))))
        result=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],
            input=''.join(json.dumps(r)+'\n' for r in rows),text=True,encoding='utf-8',capture_output=True,
            check=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        actual=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(actual),len(expected))
        for r,a,e in zip(rows,actual,expected):self.assertEqual(a,e,r)

class MeditationWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    tick=fireball.FireballTests.tick
    pose=recovery.RecoveryWorldTests.pose
    def setUp(self):
        fireball.FireballTests.setUp(self)
        p=subprocess.run([str(SERVER),'migrate-meditation-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode,0,p.stderr)
        self.sql('UPDATE characters SET hp=50,mp=0,battle_mode=0')
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=17',(EXPERIENCE[21],))
    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self,('--meditation',*recovery.FLAGS)):yield
    def cast(self):return self.packet(cat_action(args=((7,ABILITY),)))
    def packet(self,data):
        out=fireball.FireballTests.packet(self,data)
        if data==READY:self.ready_frames=out
        return out
    def launch(self):
        self.cast();self.assertEqual(self.state.get('buff_cast'),ABILITY)
        return self.tick(.661)
    def effects(self):
        return self.sql('SELECT generation,state,cast_at_epoch_ms,expires_at_epoch_ms FROM ability_effects WHERE ability_id=1332')
    def has(self,out,kind):
        marker=struct.pack('<IBII',self.character['object_id'],kind,ABILITY,self.character['object_id'])
        return marker in b''.join(bytes.fromhex(f) for f in out['frames'])
    def test_immediate_selection_zero_mp_growth_duplicate_and_natural_recovery(self):
        with self.running():
            before=self.state['character'];out=self.launch()
            self.assertTrue(self.has(out,0x1c));c=self.state['character']
            self.assertEqual((c['hp'],c['mp'],c['knowledge_xp'][17]),(50,0,EXPERIENCE[21]+1))
            effect=self.effects();self.assertEqual(effect[0][3]-effect[0][2],60000)
            self.tick(.4);self.cast();self.tick(.661)
            self.assertEqual(self.effects(),effect)
            self.assertEqual(self.state['character']['knowledge_xp'][17],EXPERIENCE[21]+1)
            self.tick(10.01);c=self.state['character']
            self.assertEqual((c['hp'],c['mp']),(58,4))
            self.assertEqual(c['nutrition'],before['nutrition'])
    def test_lower_requirement_movement_and_disconnect_never_grant_effect_or_xp(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=17',(EXPERIENCE[20],))
        with self.running():
            self.cast();self.tick(1);self.assertEqual(self.effects(),[])
            self.assertEqual(self.state['character']['knowledge_xp'][17],EXPERIENCE[20])
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=17',(EXPERIENCE[21],))
        with self.running():
            self.cast();self.pose(4209,3696);self.tick(1)
            self.assertEqual(self.effects(),[])
            # Input from another origin is also refused.
            self.cast();self.tick(1);self.assertEqual(self.effects(),[])
            self.pose(4208,3696);self.cast()
        with self.running():
            self.tick(1);self.assertEqual(self.effects(),[])
            self.assertEqual(self.state['character']['knowledge_xp'][17],EXPERIENCE[21])
    def test_expiry_before_recovery_and_reconnect_never_extend(self):
        with self.running():
            self.launch();saved=self.effects()
        with self.running():
            self.assertEqual(self.effects(),saved)
            self.assertFalse(self.has(self.packet(READY),0x1c))
            out=self.tick(61);self.assertTrue(self.has(out,0x1d))
            self.assertEqual(self.effects()[0][1],'EXPIRED')
            self.assertEqual((self.state['character']['hp'],self.state['character']['mp']),(54,3))
            self.assertFalse(self.has(self.tick(.01),0x1d))
    def test_failed_commit_rolls_back_growth_and_effect_then_retries_once(self):
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=17',(EXPERIENCE[22]-1,))
        with self.running():
            self.sql("CREATE TRIGGER fail_med_buff BEFORE INSERT ON ability_effects WHEN NEW.ability_id=1332 BEGIN SELECT RAISE(ABORT,'meditation'); END")
            before=self.snapshot();self.cast();self.now+=.661
            self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_med_buff');self.tick(.4);self.launch()
            self.assertEqual(self.state['character']['knowledge_xp'][17],EXPERIENCE[22])
            self.assertEqual(len(self.effects()),1)
    def test_expiry_failure_preserves_effect_and_prevents_recovery(self):
        with self.running():
            self.launch();self.sql("CREATE TRIGGER fail_med_expire BEFORE UPDATE OF state ON ability_effects BEGIN SELECT RAISE(ABORT,'expiry'); END")
            before=self.snapshot();self.now+=61
            self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_med_expire');out=self.tick(.01)
            self.assertTrue(self.has(out,0x1d));self.assertEqual(self.state['character']['mp'],3)
    def test_tribe_seven_first_ready_rebind_matches_original_then_travel_expiry_removes(self):
        appearance=list(self.character['appearance']);appearance[10]=7
        self.sql('UPDATE characters SET appearance=?',(json.dumps(appearance),))
        with self.running():
            self.launch();saved=self.effects()
        with self.running():
            c=self.state['character'];out=self.ready_frames
            self.assertTrue(self.has(out,0x1d));self.assertTrue(self.has(out,0x1c))
            raw=b''.join(bytes.fromhex(f) for f in out['frames']);owner=c['object_id']
            remove=struct.pack('<IBII',owner,0x1d,ABILITY,owner)
            add=struct.pack('<IBII',owner,0x1c,ABILITY,owner)
            self.assertEqual(raw.index(add),raw.index(remove)+len(remove))
            result=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],
                input=json.dumps(dict(op='player',character=c,preview=False))+'\n',capture_output=True,
                text=True,encoding='utf-8',check=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
            sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
            from probe_skill_integration import prepared
            codec,_=prepared(c,bytes.fromhex(json.loads(result.stdout)['ok']),recovery_notice=True)
            self.assertEqual(codec.call(0x482bd0,codec.actor),4)
            start=raw.index(remove);codec.dispatch(owner,[raw[start:start+len(remove)],raw[start+len(remove):start+len(remove)+len(add)]])
            self.assertEqual((codec.call(0x482b30,codec.actor),codec.call(0x482bd0,codec.actor)),(12,9))
            self.assertEqual(codec.get(codec.actor+0x4500),0)
            self.assertEqual(self.effects(),saved)
            self.assertFalse(self.has(self.packet(READY),0x1c))
            self.ok('command',text='travel k08');out=self.packet(READY)
            self.assertTrue(self.has(out,0x1c));self.assertEqual(self.effects(),saved)
            self.tick(54)
            self.ok('command',text='travel k07');self.now+=5.1;out=self.packet(READY)
            self.assertFalse(self.has(out,0x1c));self.assertEqual(self.effects()[0][1],'EXPIRED')
            self.assertEqual(self.state['character']['knowledge_xp'][17],EXPERIENCE[21]+1)
    def test_ten_persistent_effects_coexist_and_reload_without_replacement(self):
        durations={1020:180000,1021:30000,1044:30000,1046:30000,1200:60000,
            1270:30000,1271:120000,1272:30000,1273:120000}
        for ability,duration in durations.items():
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'ACTIVE',1000000,?,1000000)",(ability,1000000+duration))
        with self.running():
            self.launch();self.assertEqual(len(self.state['character']['active_effects']),10)
            self.assertEqual(self.state['character']['mp'],0)
        with self.running():
            self.assertEqual(len(self.state['character']['active_effects']),10)
            self.tick(31)
            active={e['ability_id'] for e in self.state['character']['active_effects']}
            self.assertEqual(active,{1020,1200,1271,1273,1332})

class MeditationMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup
    def test_versions_backup_rows_and_no_downgrade(self):
        for version,command in ((0,None),(1,None),(7,None),(14,'resource'),(23,'mobility'),(27,'caster')):
            self.path=self.root/str(version)/'save.sqlite3'
            if version:
                self.seed(min(version,7))
                if command:self.run_command('migrate-'+command+'-store')
            before=migration.snapshot(self.path,schema=True) if version else None
            report=self.run_command('migrate-meditation-store')
            self.assertEqual((report['from_version'],report['to_version']),(version,28))
            if before:self.check_backup(report['backup'],before)
            after=migration.snapshot(self.path,schema=True)
            if version>=23:
                for k in before:
                    if k not in ('schema','user_version'):self.assertEqual(before[k],after[k],k)
            for command in ('migrate-meditation-store','migrate-caster-store','migrate-store'):
                self.assertIsNone(self.run_command(command)['backup'])
            self.assertEqual(migration.snapshot(self.path,schema=True),after)
    def test_custom_effect_table_and_failed_rebuild_are_atomic(self):
        for index,sql in enumerate(('CREATE INDEX custom_effect ON ability_effects(owner_id)',
                'CREATE TABLE ability_effects_v20(blocked INTEGER)','PRAGMA user_version=28')):
            self.path=self.root/str(index)/'save.sqlite3';self.seed();self.run_command('migrate-caster-store')
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-meditation-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)

class MeditationTcpTests(unittest.TestCase):
    setUpClass=recovery.RecoveryTcpTests.__dict__['setUpClass']
    setUp=recovery.RecoveryTcpTests.setUp
    server=recovery.RecoveryTcpTests.server
    connected=recovery.RecoveryTcpTests.connected
    exchange=recovery.RecoveryTcpTests.exchange
    def enter(self,sock):
        recovery.RecoveryTcpTests.enter(self,sock)
        # Each real connection has a one-second anti-reconnect cast cooldown.
        time.sleep(1.05)
    snapshot=recovery.RecoveryTcpTests.snapshot
    def sql(self,statement,params=()):
        with closing(sqlite3.connect(self.path)) as db:
            rows=db.execute(statement,params).fetchall();db.commit();return rows
    def seed(self,race=0):
        result=subprocess.run([str(self.binary),'migrate-meditation-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        appearance=list(self.character['appearance']);appearance[10]=race
        self.sql('UPDATE characters SET hp=50,mp=0,appearance=?',(json.dumps(appearance),))
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=17',(EXPERIENCE[21],))
        self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=17'),[(EXPERIENCE[21],)])
    def marker(self,kind):return struct.pack('<IBII',self.character['object_id'],kind,ABILITY,self.character['object_id'])
    def wait_marker(self,sock,needle,initial=b'',timeout=14):
        from test_rust_store import receive
        raw=initial;deadline=time.monotonic()+timeout
        for _ in range(64):
            if needle in raw:return raw
            sock.settimeout(max(.01,deadline-time.monotonic()))
            try:raw+=receive(sock)
            except TimeoutError:
                self.fail('event timeout; binary='+str(self.binary)+'; raw='+raw.hex()+'; text='+raw.decode('cp949',errors='replace')+
                    '; state='+repr(self.sql('SELECT hp,mp,map,x,y,z,battle_mode,revision FROM characters'))+
                    '; xp='+repr(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=17'))+
                    '; effects='+repr(self.sql('SELECT * FROM ability_effects')))
            if time.monotonic()>=deadline:break
        self.fail('expected server event absent')
    def test_native_cast_passive_recovery_duplicate_disconnect_and_server_restart(self):
        from arcane.world_protocol import health,mana
        self.seed()
        with self.server(level=15):
            with self.connected() as sock:
                self.enter(sock)
                raw=b''.join(self.exchange(sock,cat_action(args=((7,ABILITY),))))
                self.wait_marker(sock,self.marker(0x1c),raw,timeout=4)
                self.assertEqual(self.sql('SELECT hp,mp FROM characters'),[(50,0)])
                self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=17'),[(EXPERIENCE[21]+1,)])
                effect=self.sql('SELECT generation,cast_at_epoch_ms,expires_at_epoch_ms FROM ability_effects WHERE ability_id=1332')
                raw=self.wait_marker(sock,mana(self.character['object_id'],4))
                self.assertIn(health(self.character['object_id'],58),raw)
                self.exchange(sock,cat_action(args=((7,ABILITY),)))
                self.assertEqual(self.sql('SELECT generation,cast_at_epoch_ms,expires_at_epoch_ms FROM ability_effects WHERE ability_id=1332'),effect)
            with self.connected() as sock:
                self.enter(sock);self.assertEqual(self.sql('SELECT hp,mp FROM characters'),[(58,4)])
        with self.server(level=15),self.connected() as sock:
            self.enter(sock);self.assertEqual(self.sql('SELECT hp,mp FROM characters'),[(58,4)])
            self.assertEqual(self.sql('SELECT generation,cast_at_epoch_ms,expires_at_epoch_ms FROM ability_effects WHERE ability_id=1332'),effect)
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=17'),[(EXPERIENCE[21]+1,)])
    def test_failed_cast_disconnect_preserves_save_and_retry_is_single(self):
        self.seed()
        with self.server(level=15):
            with self.connected() as sock:
                self.enter(sock)
                self.sql("CREATE TRIGGER reject_med BEFORE INSERT ON ability_effects WHEN NEW.ability_id=1332 BEGIN SELECT RAISE(ABORT,'meditation'); END")
                before=self.snapshot();sock.sendall(frame(b'#',cat_action(args=((7,ABILITY),))));sock.settimeout(4)
                # A failed store write closes the session before success publication.
                received=bytearray()
                while True:
                    data=sock.recv(8192)
                    if not data:break
                    received.extend(data)
                self.assertNotIn(self.marker(0x1c),received)
                self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER reject_med')
            with self.connected() as sock:
                self.enter(sock);raw=b''.join(self.exchange(sock,cat_action(args=((7,ABILITY),))))
                self.wait_marker(sock,self.marker(0x1c),raw,timeout=4)
                self.assertEqual(self.sql('SELECT generation FROM ability_effects WHERE ability_id=1332'),[(1,)])
                self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=17'),[(EXPERIENCE[21]+1,)])

if __name__=='__main__':unittest.main()
