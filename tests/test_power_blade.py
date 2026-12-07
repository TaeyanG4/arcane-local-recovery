"""Version 1.0.0: Power Blade native effect, schema29 and physical combat.
Synthetic high-level actors use disposable saves; no normal level61 claim.
"""
from contextlib import closing
import copy,json,sqlite3,struct,subprocess,sys,unittest
import test_fireball as fireball
import test_mana_recovery as recovery
import test_meditation as meditation
import test_rust_migration as migration
import test_archery as archery
from arcane.skill_rules import EXPERIENCE,POINTS
from arcane.world_protocol import event
from test_local_world import target_action
from test_rust_world import READY

ROOT=fireball.ROOT
SERVER=ROOT/'arcane/rust/target/debug/arcane-server.exe'
ABILITY=1049

def action(target,x=4208,y=3696):
    return fireball.action(target,x,y).replace(struct.pack('<H',1040),struct.pack('<H',ABILITY),1)

class PowerBladeNativeTests(unittest.TestCase):
    def test_eleven_effects_original_full_reload_and_single_removal(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import prepared,NativeProtocolTests
        ch=NativeProtocolTests().character()
        abilities=(1020,1021,1044,1046,1049,1200,1270,1271,1272,1273,1332)
        ch['active_effects']=[dict(ability_id=a,state='ACTIVE') for a in abilities]
        def wire(c):
            p=subprocess.run([str(ROOT/'arcane/rust/target/debug/arcane-compat.exe')],
                input=json.dumps(dict(op='player',character=c,preview=False))+'\n',
                text=True,encoding='utf-8',capture_output=True,check=True,timeout=15)
            return bytes.fromhex(json.loads(p.stdout)['ok'])
        raw=wire(ch);c,_=prepared(ch,raw,recovery_notice=True)
        self.assertEqual(c.write_actor(),raw);self.assertEqual(c.call(0x483180,c.actor),20)
        c.dispatch(ch['object_id'],[event(ch['object_id'],0x1d,struct.pack('<II',ABILITY,ch['object_id']))])
        ch['active_effects']=[e for e in ch['active_effects'] if e['ability_id']!=ABILITY]
        self.assertEqual(c.call(0x483180,c.actor),0);self.assertEqual(c.write_actor(),wire(ch))

class PowerBladeMigrationTests(unittest.TestCase):
    setUpClass=meditation.MeditationMigrationTests.__dict__['setUpClass']
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup
    def test_versions_rows_backups_and_idempotence(self):
        for version,upgrade in ((0,None),(1,None),(7,None),(20,'buff'),(27,'caster'),(28,'meditation')):
            with self.subTest(version=version):
                self.path=self.root/str(version)/'save.sqlite3'
                if version:
                    self.seed(min(version,7))
                    if upgrade:self.run_command('migrate-'+upgrade+'-store')
                before=migration.snapshot(self.path,schema=True) if version else None
                report=self.run_command('migrate-power-blade-store')
                self.assertEqual((report['from_version'],report['to_version']),(version,29))
                if before:self.check_backup(report['backup'],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=20:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
                for name in ('power-blade','meditation','caster'):
                    self.assertIsNone(self.run_command('migrate-'+name+'-store')['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)
    def test_custom_schema_failed_rebuild_and_forged_version_preserve_bytes(self):
        for i,sql in enumerate(('CREATE INDEX custom_blade ON ability_effects(owner_id)',
                'CREATE TABLE ability_effects_v20(blocked INTEGER)','PRAGMA user_version=29')):
            self.path=self.root/str(i)/'save.sqlite3';self.seed();self.run_command('migrate-meditation-store')
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-power-blade-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)

class PowerBladeWorldTests(unittest.TestCase):
    race=5
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=recovery.MageProgressionTests.pose
    def setUp(self):
        recovery.MageProgressionTests.setUp(self)
        self.sql('UPDATE base_stat_progress SET int_points=?',(POINTS[30],))
        self.sql('UPDATE characters SET hp=44,mp=90,battle_mode=1')
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[61],))
    def running(self,enabled=True,extra=()):
        return fireball.FireballTests.running(self,(('--power-blade',) if enabled else ()) + extra)
    def cast(self):
        c=self.state['character'];return self.packet(action(c['object_id'],c['x'],c['y']))
    def launch(self):
        self.cast();self.assertEqual(self.state.get('buff_cast'),ABILITY);return self.tick(.661)
    def effects(self):return self.sql('SELECT generation,state,cast_at_epoch_ms,expires_at_epoch_ms FROM ability_effects WHERE ability_id=1049')
    def marker(self,kind):return struct.pack('<IBII',self.character['object_id'],kind,ABILITY,self.character['object_id'])
    def test_native_self_cast_cost_duplicate_exact_expiry_and_reload(self):
        with self.running():
            before=copy.deepcopy(self.state['character']);self.cast();self.tick(.659)
            self.assertEqual(self.state['character']['mp'],90);self.assertEqual(self.effects(),[])
            out=self.tick(.002);self.assertIn(self.marker(0x1c),b''.join(bytes.fromhex(f) for f in out['frames']))
            c=self.state['character'];self.assertEqual((c['mp'],c['knowledge_xp'][3]),(30,EXPERIENCE[61]+1))
            self.assertEqual(self.effects()[0][3]-self.effects()[0][2],30000)
            body=struct.pack('<III6h5I',153,c['object_id'],c['object_id'],c['x'],c['y'],c['z'],c['x'],c['y'],c['z'],0,ABILITY,0,0,0)
            self.assertIn(body,b''.join(bytes.fromhex(f) for f in out['frames']))
            self.tick(.4);self.cast();self.tick(.661);saved=self.effects()
            self.assertEqual(len(saved),1);self.assertEqual(self.state['character']['mp'],30)
            self.assertNotIn(self.marker(0x1c),b''.join(bytes.fromhex(f) for f in self.packet(READY)['frames']))
        with self.running():
            self.assertEqual(self.effects(),saved);out=self.tick(31)
            self.assertIn(self.marker(0x1d),b''.join(bytes.fromhex(f) for f in out['frames']))
            self.assertEqual(self.effects()[0][1],'EXPIRED')
    def test_requirements_bad_target_movement_and_old_schema_do_not_charge(self):
        for enabled,level,mp in ((False,61,90),(True,60,90),(True,61,59)):
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[level],))
            self.sql('UPDATE characters SET mp=?',(mp,))
            with self.running(enabled):
                self.cast();self.tick(1);self.assertEqual(self.effects(),[])
                self.assertEqual(self.state['character']['mp'],mp)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[61],))
        self.sql('UPDATE characters SET mp=90')
        with self.running():
            c=self.state['character'];target=self.state['targets'][0]['wire_id']
            for request in (action(target),action(c['object_id'],c['x']+1,c['y']),
                    action(c['object_id']).replace(b'\x05Y'+struct.pack('<I',c['object_id']),b'\xffY',1)):
                self.packet(request);self.tick(1);self.assertEqual(self.effects(),[])
            self.cast();self.pose(c['x']+1,c['y']);self.tick(1);self.assertEqual(self.effects(),[])
            self.assertEqual(self.state['character']['mp'],90)
    def test_commit_and_expiry_failure_are_atomic(self):
        with self.running():
            self.sql("CREATE TRIGGER fail_blade BEFORE INSERT ON ability_effects WHEN NEW.ability_id=1049 BEGIN SELECT RAISE(ABORT,'blade'); END")
            before=self.snapshot();self.cast();self.now+=.661
            self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_blade');self.tick(.4);self.launch()
            self.sql("CREATE TRIGGER fail_blade BEFORE UPDATE ON ability_effects WHEN OLD.ability_id=1049 BEGIN SELECT RAISE(ABORT,'blade'); END")
            before=self.snapshot();self.now+=31
            self.assertIn('error',self.request('tick'));self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_blade');self.ok('tick');self.assertEqual(self.effects()[0][1],'EXPIRED')
    def test_physical_bonus_before_food_penalty_and_magic_unchanged(self):
        for mode,poisoned in (('melee',False),('melee',True),('magic',False)):
            with self.subTest(mode=mode,poisoned=poisoned):
                self.setUp()
                if poisoned:self.sql('UPDATE character_nutrition SET food_poisoned=1')
                with self.running():
                    self.launch();target=next(t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01')
                    hp=self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target['wire_id'],))[0][0]
                    self.pose(target['x']-32,target['y']);self.tick(.4);c=self.state['character']
                    if mode=='melee':
                        self.packet(target_action(1,target['wire_id'],c['x'],c['y']))
                        damage=12 if poisoned else 25
                    else:
                        self.tick(.4);self.packet(fireball.action(target['wire_id'],c['x'],c['y']))
                        self.tick(.661);self.tick(2);damage=18
                    self.assertEqual(self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target['wire_id'],)),[(hp-damage,)])
    def test_bow_launch_locks_bonus_even_when_effect_expires_before_impact(self):
        p=subprocess.run([str(SERVER),'migrate-power-blade-store','--save',str(self.path)],capture_output=True,text=True,encoding='utf-8',timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        self.sql("INSERT INTO items VALUES(140000080,1,30,1,1,16,255,'local_yahya_bow30_v1')")
        self.sql("INSERT INTO items VALUES(140000081,1,70,5,0,2,255,'local_yahya_arrow_v1')")
        with self.running(extra=('--monster-ai','--projectile-control','--arrow-control','--archery','--session','7')):
            self.launch();self.tick(29.55)
            target=next(t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01')
            hp=self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target['wire_id'],))[0][0]
            self.pose(target['x']-128,target['y']);c=self.state['character']
            self.packet(target_action(1,target['wire_id'],c['x'],c['y']));self.tick(.397)
            self.assertEqual(self.sql('SELECT quantity FROM items WHERE wire_id=140000081'),[(4,)])
            self.tick(.1);self.assertEqual(self.effects()[0][1],'EXPIRED')
            for _ in range(20):self.tick(.066)
            self.assertEqual(self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target['wire_id'],)),[(hp-31,)])

class PowerBladeTcpTests(unittest.TestCase):
    setUpClass=meditation.MeditationTcpTests.__dict__['setUpClass']
    setUp=meditation.MeditationTcpTests.setUp
    sql=meditation.MeditationTcpTests.sql
    server=meditation.MeditationTcpTests.server
    connected=meditation.MeditationTcpTests.connected
    exchange=meditation.MeditationTcpTests.exchange
    enter=meditation.MeditationTcpTests.enter
    wait_marker=meditation.MeditationTcpTests.wait_marker
    def test_fragmented_self_click_duplicate_and_server_restart(self):
        self.store.claim_grant(self.character['id'])
        p=subprocess.run([str(self.binary),'migrate-power-blade-store','--save',str(self.path)],capture_output=True,text=True,encoding='utf-8',timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        appearance=list(self.character['appearance']);appearance[10]=5
        self.sql('UPDATE characters SET appearance=?,mp=90',(json.dumps(appearance),))
        self.sql('UPDATE base_stat_progress SET int_points=?',(POINTS[30],))
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(EXPERIENCE[61],))
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);x,y=self.sql('SELECT x,y FROM characters')[0]
            request=action(self.character['object_id'],x,y)
            raw=b''.join(self.exchange(sock,request,fragmented=True))
            marker=struct.pack('<IBII',self.character['object_id'],0x1c,ABILITY,self.character['object_id'])
            self.wait_marker(sock,marker,raw,timeout=4)
            self.exchange(sock,request,request,fragmented=True)
            self.assertEqual(self.sql('SELECT mp FROM characters'),[(30,)])
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=3'),[(EXPERIENCE[61]+1,)])
            saved=self.sql('SELECT * FROM ability_effects WHERE ability_id=1049')
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);rows=self.sql('SELECT * FROM ability_effects WHERE ability_id=1049')
            self.assertEqual(rows[0][:-1],saved[0][:-1]);self.assertEqual(self.sql('SELECT mp FROM characters'),[(30,)])

if __name__=='__main__':unittest.main()
