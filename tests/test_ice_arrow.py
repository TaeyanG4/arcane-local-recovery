"""Version 1.2.0: native Ice Arrow, transactional impact, expiry and migration."""
import hashlib,struct,unittest,json,subprocess,sys,sqlite3,os,copy
from pathlib import Path
from contextlib import closing
import test_pashat_fireball as pashat
import test_fireball as fireball
import test_meditation as meditation
import test_rust_migration as migration
from arcane.skill_rules import EXPERIENCE
from arcane import client_frontier_patch as patch,client_arrow_patch as arrows
from arcane.arcane_protocol import frame
from arcane.world_protocol import event
from arcane.client_image import verify_windows_image_bytes
from prepare_runtime import SOURCE,build_client

class IceHarness(pashat.PashatHarness):
    def __init__(self):
        super().__init__()
        self.c.load_sfx(((50,'SI_ICEARROW','icearrow'),(54,'SI_ICEARROW1','icearrow1'),
            (83,'SI_FIREBALL2','fireball2'),(78,'SI_ELECTRONIC_BOLT','electronic_bolt'),
            (5,'SI_ARROW','arrow'),(6,'SI_BOLT','bolt'),(44,'SI_FIREBALL','fireball'),
            (45,'SI_FIREBALL_SUB','fireballSub'),(37,'SI_EXPLOSION3','explosion3')))
        code,labels=patch.ice_code()
        self.c.uc.mem_write(patch.PASHAT_CODE_VA,code+bytes(patch.ICE_CODE_SIZE-len(code)))
        self.c.uc.ctl_remove_cache(patch.PASHAT_CODE_VA,patch.PASHAT_CODE_VA+patch.ICE_CODE_SIZE)
        for site,old,label in patch.ice_hooks():
            self.c.uc.mem_write(site,patch.ice_hook(site,labels,label,len(old)))
            self.c.uc.ctl_remove_cache(site,site+len(old))
    def wire(self,op,token,*,ability=1241,source=None,target=None,session=7,owner=None):
        return frame(b'#',struct.pack('<4sHBB7I',b'PFX5',5,op,0,session,
            self.player['object_id'] if owner is None else owner,token,
            self.player['object_id'] if source is None else source,
            self.animal['object_id'] if target is None else target,ability,0))
    def spawn(self,token=None,ability=1241):
        if token is not None:self.feed(self.wire(1,token,ability=ability))
        payload=struct.pack('<III6h5I',88 if ability==1241 else 98,
            self.animal['object_id'],self.player['object_id'],4496,3696,0,4208,3696,0,0,ability,0,0,0)
        self.c.dispatch(self.player['object_id'],[event(self.player['object_id'],0x18,payload)])
        return self.effects[-1]
    def slots(self):
        return [struct.unpack('<5I',self.c.uc.mem_read(patch.PASHAT_STATE_VA+patch.ICE_SLOTS+i*patch.ICE_SLOT_SIZE,20))
                for i in range(arrows.SLOT_COUNT)]
    def tracked(self,token):return [r[3] for r in self.slots() if r[0]==token]

class IceArrowNativeTests(unittest.TestCase):
    def test_exact_reverse_verification_old_image_and_tamper_rejection(self):
        previous,_=build_client((SOURCE/'Main.exe').read_bytes(),equipment_sale=True,
            frontier=True,infected=True,casters=True,pashat=True)
        self.assertEqual(hashlib.sha256(previous).hexdigest(),patch.PASHAT_SHA256)
        data=bytearray(previous)
        def replace(at,before,after,reason):
            self.assertEqual(data[at:at+len(before)],before,reason)
            self.assertEqual(len(before),len(after));data[at:at+len(before)]=after
        patch.apply_ice_patch(data,replace);patch.verify_ice_patch(data);verify_windows_image_bytes(data)
        for at in (patch.PASHAT_CODE_RAW,patch.PASHAT_CODE_RAW+patch.ICE_CODE_SIZE-1,
                   patch.ICE_CHILD_SITE-0x400000,0x4a1981-0x400000,len(data)-1):
            altered=bytearray(data);altered[at]^=1
            with self.subTest(at=at),self.assertRaises(ValueError):patch.verify_ice_patch(altered)
        with self.assertRaises(ValueError):patch.verify_ice_patch(previous)
        print('ice image',hashlib.sha256(data).hexdigest(),flush=True)

    def test_warmup_and_flight_cancel_both_without_canceling_fireball(self):
        h=IceHarness();warmup=h.spawn(1);h.tick(3)
        self.assertEqual(h.tracked(1),[warmup]);h.feed(h.wire(2,1));h.tick(48)
        self.assertTrue(h.removed(warmup));self.assertEqual(h.effects,[warmup])
        parent=h.spawn(2);other=h.spawn(3,1240);h.tick(9)
        group=h.tracked(2);self.assertEqual(len(group),2);self.assertIn(parent,group)
        self.assertEqual({h.c.get(p) for p in group},{0x510cbc,0x510c5c})
        h.feed(h.wire(2,2));h.feed(h.wire(2,2))
        self.assertTrue(all(h.removed(p) for p in group));self.assertFalse(h.removed(other))
        self.assertEqual(h.tracked(2),[]);self.assertEqual(h.tracked(3),[other])
        h.tick(48);self.assertTrue(h.removed(other));self.assertEqual(h.closed,0)

    def test_retire_keeps_native_flight_and_parent_destruction_keeps_child_bound(self):
        h=IceHarness();h.spawn(1);h.tick(9);group=h.tracked(1)
        self.assertEqual(len(group),2);h.feed(h.wire(3,1));h.feed(h.wire(2,1))
        self.assertFalse(any(h.removed(p) for p in group));self.assertEqual(h.tracked(1),[])
        h.tick(48);self.assertTrue(h.removed(group[1]))
        parent=h.spawn(2);h.tick(9);group=h.tracked(2);self.assertEqual(len(group),2)
        h.c.reading=False;h.c.call(0x4959e0,parent,[1])
        self.assertEqual(h.tracked(2),[group[1]])
        h.feed(h.wire(2,2));self.assertTrue(h.removed(group[1]));self.assertEqual(h.closed,0)

    def test_foreign_records_and_wrong_class_never_cancel_another_projectile(self):
        h=IceHarness();parent=h.spawn(1);other=h.spawn(2,1240);h.tick(9)
        group=h.tracked(1);self.assertEqual(len(group),2)
        for kwargs in (dict(ability=1240),dict(session=6),dict(owner=1000008),dict(target=50000002)):
            h.feed(h.wire(2,1,**kwargs));self.assertFalse(any(h.removed(p) for p in group))
            self.assertEqual(h.tracked(1),group)
        # An otherwise live member with the same caster/target but the wrong
        # native class cannot replace this cast's warmup identity.
        index=next(i for i,r in enumerate(h.slots()) if r[3]==parent)
        h.c.put(patch.PASHAT_STATE_VA+patch.ICE_SLOTS+index*20+12,other)
        h.feed(h.wire(2,1));self.assertFalse(h.removed(other));self.assertFalse(h.removed(parent))
        self.assertTrue(h.removed(group[1]));self.assertEqual(h.tracked(1),[])
        self.assertEqual(h.tracked(2),[other]);self.assertEqual(h.closed,0)

class IceArrowWorldTests(unittest.TestCase):
    setUpClass=pashat.PashatWorldTests.__dict__['setUpClass']
    sql=pashat.PashatWorldTests.sql
    snapshot=pashat.PashatWorldTests.snapshot
    ok=pashat.PashatWorldTests.ok
    packet=pashat.PashatWorldTests.packet
    tick=pashat.PashatWorldTests.tick
    pose=pashat.PashatWorldTests.pose
    target_hp=pashat.PashatWorldTests.target_hp
    launch=pashat.PashatWorldTests.launch
    impact=pashat.PashatWorldTests.impact
    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=13',(EXPERIENCE[11],))
    def running(self,enabled=True):
        return fireball.FireballTests.running(self,pashat.FLAGS+(('--ice-arrow',) if enabled else ()))
    def cast(self,ability=1241):return pashat.PashatWorldTests.cast(self,ability)
    def effects(self):
        return self.sql('SELECT ability_id,generation,cast_at_epoch_ms,expires_at_epoch_ms FROM target_effects ORDER BY ability_id')
    def status_count(self,frames,kind):
        needle=event(self.target['wire_id'],kind,struct.pack('<II',1241,self.state['character']['object_id'])).hex()
        return sum(raw.count(needle) for raw in frames)

    def test_mana_warmup_damage_separate_growth_effect_and_no_stack_on_reconnect(self):
        with self.running():
            before=self.state['character'];launched=self.launch()
            self.assertEqual(self.state['character']['mp'],before['mp']-14)
            self.assertEqual([r[9] for r in pashat.controls(launched)],[1241])
            self.assertEqual(self.effects(),[])
            for _ in range(8):self.tick(.066)
            self.assertEqual(self.target_hp(),40);self.assertEqual(self.effects(),[])
            out=self.impact();self.assertIn(40-self.target_hp(),range(15,23))
            self.assertEqual([r[2] for r in pashat.controls(out)],[3])
            self.assertEqual(self.status_count(out['frames'],0x1c),1)
            self.assertEqual(self.state['character']['knowledge_xp'][13],EXPERIENCE[11]+1)
            self.assertEqual(self.state['character']['knowledge_xp'][3],100)
            effects=self.effects();self.assertEqual(len(effects),1)
            self.assertEqual(effects[0][0],1241);self.assertEqual(effects[0][3]-effects[0][2],8000)
        # Controlled nonlethal fixture: preserve the first effect, restore only
        # this disposable creature's HP so random damage cannot kill cast two.
        self.sql('UPDATE encounters SET hp=40 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.assertEqual(self.effects(),effects)
            self.launch();out=self.impact()
            self.assertEqual(self.status_count(out['frames'],0x1c),0)
            self.assertEqual(self.effects(),effects)
            self.tick(8.1);self.assertEqual(self.effects(),[])

    def test_runtime_level_mana_gates_and_launch_recheck(self):
        with self.running(False):
            before=self.snapshot();self.cast();self.tick(2);self.assertEqual(self.snapshot(),before)
        for mp,xp in ((13,EXPERIENCE[11]),(14,EXPERIENCE[10])):
            self.sql('UPDATE characters SET mp=?',(mp,))
            self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=13',(xp,))
            with self.running():
                before=self.snapshot();self.cast();self.tick(2);self.assertEqual(self.snapshot(),before)
        self.sql('UPDATE characters SET mp=14')
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=13',(EXPERIENCE[11],))
        with self.running():
            self.cast();self.sql('UPDATE characters SET mp=13')
            before=self.snapshot();self.tick(.661)
            self.assertEqual(self.snapshot(),before);self.assertEqual(self.state['projectiles'],0)

    def test_exact_mana_and_lethal_hit_does_not_leave_target_effect(self):
        self.sql('UPDATE characters SET mp=14')
        self.sql('UPDATE encounters SET hp=15 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.launch();self.assertEqual(self.state['character']['mp'],0)
            out=self.impact();self.assertEqual(self.target_hp(),0)
            self.assertEqual(self.effects(),[]);self.assertEqual(self.status_count(out['frames'],0x1c),0)
            self.assertEqual(self.state['character']['knowledge_xp'][13],EXPERIENCE[11]+1)
            self.assertEqual(self.state['character']['kills'],1)
        with self.running():self.assertEqual(self.effects(),[])

    def test_chilled_monster_recovery_interval_and_expiry(self):
        with self.running():pass
        self.sql('INSERT INTO target_effects SELECT owner_id,spawn_key,1241,wire_id,generation,1,1000000,1008000,1000000 FROM encounters WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            self.pose(4272,3696);self.ok('attack',target=self.target['wire_id'])
            hp=self.state['character']['hp'];self.tick(.4);self.tick(.36)
            self.assertLess(self.state['character']['hp'],hp)
            brain=self.state['monsters'][str(self.target['wire_id'])]
            self.assertEqual(brain['mode'],'recover');self.assertAlmostEqual(brain['deadline']-self.now,.966)
            # Moving safely out of reach allows expiry without modifying HP.
            self.pose(3744,3696);self.tick(8.1);self.assertEqual(self.effects(),[])


    def test_cancel_during_native_warmup_and_late_failure_is_atomic(self):
        with self.running():
            self.launch();self.tick(.264)
            out=self.ok('command',text='travel L12')
            self.assertEqual([r[2] for r in pashat.controls(out)],[2])
            self.assertEqual(self.state['projectiles'],0);self.assertEqual(self.target_hp(),40)
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=13'),[(EXPERIENCE[11],)])
            self.assertEqual(self.effects(),[])
        # A new isolated fixture verifies rollback after both damage and XP
        # were attempted, at the final target-effect insert.
        self.setUp()
        with self.running():
            self.launch()
            self.sql("CREATE TRIGGER ice_fail BEFORE INSERT ON target_effects BEGIN SELECT RAISE(ABORT,'ice test'); END")
            failed=False
            for _ in range(45):
                before=self.snapshot();self.now+=.066;out=self.request('tick')
                if 'error' in out:
                    self.assertEqual(self.snapshot(),before);failed=True;break
            self.assertTrue(failed);self.sql('DROP TRIGGER ice_fail');self.ok('state')
            self.assertEqual(self.state['projectiles'],0);self.assertEqual(self.target_hp(),40)
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=13'),[(EXPERIENCE[11],)])
            self.assertEqual(self.effects(),[])

    def test_independent_expiry_under_frozen_epoch_and_clock_rollback(self):
        with self.running():
            self.launch();self.impact();ice=self.effects()[0]
        self.sql('INSERT INTO target_effects SELECT owner_id,spawn_key,1043,wire_id,generation,1,?,? ,? FROM encounters WHERE wire_id=?',
            (ice[2],ice[2]+12000,ice[2],self.target['wire_id']))
        with self.running():
            epoch=1000000+round((self.now-100)*1000)
            self.now+=8.1;self.ok('tick',epoch_ms=epoch)
            self.assertEqual([e[0] for e in self.effects()],[1043])
            self.now+=.01;self.ok('tick',epoch_ms=ice[2]-1)
            self.assertEqual(self.effects(),[])

    def test_original_full_npc_three_effects_and_separate_removal(self):
        from test_monster_movement import prepared
        from native_codec import OBJ
        sys.path.insert(0,str(fireball.ROOT/'inspection/dagger-sword-research'))
        from probe_dagger_attack import read_into
        c,player,animal,owner,target=prepared(150)
        abilities=(1041,1043,1241)
        for ability in abilities:c.dispatch(player['object_id'],[event(animal['object_id'],0x1c,struct.pack('<II',ability,player['object_id']))])
        c.actor=target;expected=c.write_actor()
        animal['active_effects']=[dict(ability_id=a,state='ACTIVE') for a in abilities]
        result=subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],input=json.dumps(dict(op='player',character=animal,preview=False))+'\n',text=True,encoding='utf-8',capture_output=True,timeout=10,check=True)
        raw=bytes.fromhex(json.loads(result.stdout)['ok']);self.assertEqual(raw,expected)
        fresh=c.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(c,fresh,raw);c.call(0x47d720,fresh)
        self.assertEqual(c.call(0x482500,fresh,[18,100]),101)
        c.dispatch(player['object_id'],[event(animal['object_id'],0x1d,struct.pack('<II',1241,player['object_id']))])
        self.assertEqual(c.call(0x482500,target,[18,100]),100)
        self.assertEqual(c.call(0x483120,target),5)

class IceArrowMigrationTests(unittest.TestCase):
    setUpClass=meditation.MeditationMigrationTests.__dict__['setUpClass']
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup
    def test_versions_backups_preserve_rows_and_idempotence(self):
        for version,upgrade in ((0,None),(1,None),(6,None),(7,None),(18,'tactics'),(19,'debuff'),(23,'mobility'),(26,'infected'),(27,'caster'),(28,'meditation'),(29,'power-blade')):
            with self.subTest(version=version):
                self.path=self.root/str(version)/'save.sqlite3'
                if version:
                    self.seed(min(version,7))
                    if upgrade:self.run_command('migrate-'+upgrade+'-store')
                before=migration.snapshot(self.path,schema=True) if version else None
                report=self.run_command('migrate-ice-store')
                self.assertEqual((report['from_version'],report['to_version']),(version,30))
                if before:self.check_backup(report['backup'],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=27:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(after[key],before[key],key)
                for command in ('ice','power-blade','caster'):
                    self.assertIsNone(self.run_command('migrate-'+command+'-store')['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)
    def test_collision_custom_index_and_forged_version_are_atomic(self):
        for index,sql in enumerate(('CREATE TABLE old_ice_effects(blocked INTEGER)',
                'CREATE INDEX custom_ice ON target_effects(owner_id)','PRAGMA user_version=30')):
            self.path=self.root/str(index)/'save.sqlite3';self.seed();self.run_command('migrate-power-blade-store')
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-ice-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)

class IceArrowTcpTests(unittest.TestCase):
    setUpClass=pashat.PashatTcpTests.__dict__['setUpClass']
    setUp=pashat.PashatTcpTests.setUp
    server=pashat.PashatTcpTests.server
    connected=pashat.PashatTcpTests.connected
    exchange=pashat.PashatTcpTests.exchange
    enter=pashat.PashatTcpTests.enter
    sql=pashat.PashatTcpTests.sql
    snapshot=pashat.PashatTcpTests.snapshot
    collect=pashat.PashatTcpTests.collect
    def test_fragmented_duplicate_hit_reconnect_and_old_image_gate(self):
        self.store.claim_grant(self.character['id'])
        self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=13',(EXPERIENCE[11],))
        with self.server(level=17),self.connected() as sock:
            self.assertTrue(self.ready['client_features']['ice'])
            self.assertEqual(self.sql('PRAGMA user_version'),[(30,)])
            self.enter(sock);target=self.sql("SELECT wire_id FROM encounters WHERE spawn_key='K07/fowl/01'")[0][0]
            mp=self.sql('SELECT mp FROM characters')[0][0]
            action=fireball.action(target).replace(struct.pack('<H',1040),struct.pack('<H',1241),1)
            self.exchange(sock,action,action,fragmented=True)
            raw,records=self.collect(sock,1,3)
            self.assertEqual([(r[2],r[9]) for r in records],[(1,1241),(3,1241)])
            self.assertEqual(self.sql('SELECT mp FROM characters'),[(mp-14,)])
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=13'),[(EXPERIENCE[11]+1,)])
            self.assertIn(40-self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target,))[0][0],range(15,23))
            effect=self.sql('SELECT ability_id,generation,cast_at_epoch_ms,expires_at_epoch_ms FROM target_effects')
            self.assertEqual(len(effect),1);self.assertEqual(effect[0][0],1241)
        with self.server(level=17),self.connected() as sock:
            self.enter(sock)
            self.assertEqual(self.sql('SELECT mp FROM characters'),[(mp-14,)])
            self.assertEqual(self.sql('SELECT ability_id,generation,cast_at_epoch_ms,expires_at_epoch_ms FROM target_effects'),effect)
            self.assertEqual(self.sql('SELECT experience FROM knowledge_progress WHERE knowledge_id=13'),[(EXPERIENCE[11]+1,)])
        with self.server(level=16),self.connected() as sock:
            self.enter(sock)
            self.assertNotIn('ice',self.ready['client_features'])
            hp=self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target,))
            self.exchange(sock,action,fragmented=True)
            self.assertEqual(self.sql('SELECT mp FROM characters'),[(mp-14,)])
            self.assertEqual(self.sql('SELECT hp FROM encounters WHERE wire_id=?',(target,)),hp)

@unittest.skipUnless(os.environ.get("ARCANE_LONG_PROGRESSION")=="1","set ARCANE_LONG_PROGRESSION=1 for the long earned-growth scenario")
class IceArrowProgressionTests(unittest.TestCase):
    knowledge=13
    race=4
    setUp=pashat.recovery.MageProgressionTests.setUp
    sql=pashat.recovery.MageProgressionTests.sql
    ok=pashat.recovery.MageProgressionTests.ok
    packet=pashat.recovery.MageProgressionTests.packet
    tick=pashat.recovery.MageProgressionTests.tick
    pose=pashat.recovery.MageProgressionTests.pose
    @classmethod
    def setUpClass(cls):
        fireball.FireballTests.setUpClass.__func__(cls)
        if explicit:=os.environ.get('ARCANE_RUST_WORLD_TEST_BINARY'):
            cls.binary=Path(explicit).resolve()
            if not cls.binary.is_file():raise ValueError('Explicit progression binary missing')
    def running(self):
        return fireball.FireballTests.running(self,(*pashat.casters.FLAGS,'--pashat-spells','--ice-arrow'))
    def test_initial_pashat_one_to_eleven_then_ice_arrow_without_grants(self):
        casts=rest_ticks=0
        with self.running():
            self.assertEqual(self.state['character']['knowledge_xp'][13],100)
            starter=copy.deepcopy(self.state['character']['items'])
            while self.state['character']['knowledge_xp'][13]<=EXPERIENCE[11]:
                self.assertLess(casts,EXPERIENCE[11])
                ice=self.state['character']['knowledge_xp'][13]>=EXPERIENCE[11]
                cost=14 if ice else 10;ability=1241 if ice else 1240
                self.pose(3744,3696)
                for _ in range(60):
                    c=self.state['character']
                    if c['hp']>=c['base_levels'][3]*4 and c['mp']>=cost:break
                    self.tick(10.01);rest_ticks+=1
                else:self.fail('natural recovery stalled')
                for _ in range(8):
                    target=next((t for t in self.state['targets'] if t['spawn_key']=='K07/fowl/01'),None)
                    if target:break
                    self.tick(10.01);rest_ticks+=1
                self.assertIsNotNone(target)
                self.pose(target['x']-128,target['y']);c=self.state['character']
                xp,mp=c['knowledge_xp'][13],c['mp']
                self.packet(fireball.action(target['wire_id'],c['x'],c['y']).replace(struct.pack('<H',1040),struct.pack('<H',ability),1))
                self.assertEqual(self.state['casting_target'],target['wire_id'])
                for _ in range(35 if ice else 25):self.tick(.066)
                self.assertEqual(self.state['character']['knowledge_xp'][13],xp+1)
                self.assertEqual(self.state['character']['mp'],mp-cost);casts+=1
                self.assertTrue(self.state['ready']);self.assertEqual(self.state['character']['map'],'K07')
                if casts%200==0:print('Pashat progression',casts,'casts; simulated seconds',round(self.now-100,2),flush=True)
            saved=copy.deepcopy(self.state['character'])
            self.assertEqual(casts,EXPERIENCE[11]-100+1)
            self.assertEqual(saved['knowledge_xp'][13],EXPERIENCE[11]+1)
            self.assertEqual(saved['knowledge_xp'][3],100)
            self.assertEqual(saved['gold'],0);self.assertEqual(saved['items'],starter)
            print('Normal Pashat 1 to 11 plus Ice Arrow:',json.dumps(dict(casts=casts,kills=saved['kills'],rest_ticks=rest_ticks,
                xp=saved['knowledge_xp'][13],gold=saved['gold'],simulated_seconds=round(self.now-100,2))),flush=True)
        with self.running():
            for key in ('knowledge_xp','base_points','mp','hp','gold','kills','items'):
                self.assertEqual(self.state['character'][key],saved[key],key)

if __name__=='__main__':unittest.main()
