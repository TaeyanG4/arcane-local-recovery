"""Version 1.1.0: native Pashat PFX5, separate growth and genuine starting progression."""
from contextlib import contextmanager
import json,struct,subprocess,sys,time,unittest
import test_fireball as fireball
import test_caster_hunting as casters
import test_projectile_control as controls1
import test_mana_recovery as recovery
from test_cat_soul import cat_action
from test_rust_world import READY
from test_client_projectile import ProjectileHarness
from test_client_arrow import ArrowHarness
from test_client_archery import BowHarness
from arcane import client_frontier_patch as patch,client_arrow_patch as arrows
from arcane.arcane_protocol import FrameReader,frame
from arcane.world_protocol import event
from arcane.skill_rules import EXPERIENCE
from prepare_runtime import SOURCE,build_client
from arcane.client_image import verify_windows_image_bytes

ROOT=fireball.ROOT
FLAGS=("--monster-ai","--projectile-control","--pashat-spells","--session","7")

def controls(out):
    return [struct.unpack("<4sHBB7I",body) for raw in out["frames"]
        for _,body in FrameReader().feed(bytes.fromhex(raw)) if body[:4]==b"PFX5"]

class PashatHarness(casters.CasterEffectHarness):
    def __init__(self):
        super().__init__()
        self.c.load_sfx(((83,"SI_FIREBALL2","fireball2"),))
        code,labels=patch.pashat_code();self.c.uc.mem_write(patch.PASHAT_CODE_VA,code)
        self.c.uc.ctl_remove_cache(patch.PASHAT_CODE_VA,patch.PASHAT_CODE_VA+len(code))
        for site,old,label in patch.pashat_hooks():
            self.c.uc.mem_write(site,patch.caster_hook(site,labels,label,len(old)))
            self.c.uc.ctl_remove_cache(site,site+len(old))
    def wire(self,op,token,*,source=None,target=None,session=7,owner=None):
        return frame(b"#",struct.pack("<4sHBB7I",b"PFX5",5,op,0,session,
            self.player["object_id"] if owner is None else owner,token,
            self.player["object_id"] if source is None else source,
            self.animal["object_id"] if target is None else target,1240,0))
    def spawn(self,token=None):
        if token is not None:self.feed(self.wire(1,token))
        body=struct.pack("<III6h5I",98,self.animal["object_id"],self.player["object_id"],
            4496,3696,0,4208,3696,0,0,1240,0,0,0)
        self.c.dispatch(self.player["object_id"],[event(self.player["object_id"],0x18,body)])
        return self.effects[-1]
    def slots(self):
        return [struct.unpack("<4I",self.c.uc.mem_read(patch.PASHAT_STATE_VA+arrows.SLOTS+i*16,16))
            for i in range(arrows.SLOT_COUNT)]
    def binding(self,token,p):return (token,self.player["object_id"],self.animal["object_id"],p)

class PashatNativeTests(unittest.TestCase):
    def test_exact_image_and_original_growth_match_rust(self):
        raw,manifest=build_client((SOURCE/"Main.exe").read_bytes(),equipment_sale=True,
            frontier=True,infected=True,casters=True,pashat=True)
        patch.verify_pashat_patch(raw);verify_windows_image_bytes(raw)
        self.assertTrue(manifest["pashat"])
        for offset in (patch.PASHAT_CODE_RAW,patch.PASHAT_CODE_RAW+1027,0x488d4,0x959e3,len(raw)-1):
            bad=bytearray(raw);bad[offset]^=1
            with self.assertRaises(ValueError):patch.verify_pashat_patch(bad)
        with self.assertRaises(ValueError):build_client((SOURCE/"Main.exe").read_bytes(),pashat=True)
        sys.path.insert(0,str(ROOT/"inspection/astra-first-skill"))
        from probe_skill_integration import prepared,NativeProtocolTests,base_points
        rows=[];expected=[]
        for race in range(11):
            for stats in ([15,16,17,18],[90,90,90,80],[99,99,99,53]):
                ch=NativeProtocolTests().character();ch["appearance"][10]=race
                ch["appearance"][:4]=stats;ch["knowledge_xp"]=[100]*21
                c,ch=prepared(ch);before=list(map(int,base_points(c)))
                c.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",13,170))])
                rows.append(dict(op="attack_spell_rules",knowledge=13,race=race,points=before,xp=169))
                expected.append(dict(ok=dict(cap=100 if race==4 else 50,growth=list(map(int,base_points(c))),advance=170)))
        result=subprocess.run([str(ROOT/"arcane/rust/target/debug/arcane-compat.exe")],
            input="".join(json.dumps(r)+"\n" for r in rows),capture_output=True,text=True,encoding="utf-8",check=True,timeout=15)
        self.assertEqual([json.loads(l) for l in result.stdout.splitlines()],expected)

    def test_native_cancel_retire_replay_and_five_independent_tables(self):
        h=PashatHarness();a=h.spawn(1);b=h.spawn(2)
        self.assertEqual(h.c.get(a),0x5106b8);self.assertIn(h.binding(1,a),h.slots())
        h.tick(2);h.feed(h.wire(2,1));self.assertTrue(h.removed(a));self.assertFalse(h.removed(b))
        h.feed(h.wire(3,2));h.feed(h.wire(2,2));self.assertFalse(h.removed(b))
        h.tick(48);self.assertTrue(h.removed(b));self.assertFalse(any(r[0] for r in h.slots()))
        pairs=((ProjectileHarness,1),(ArrowHarness,1),(BowHarness,1),(casters.CasterEffectHarness,1))
        pointers=[]
        for harness,token in pairs:
            h.feed(harness.wire(h,1,token));pointers.append(harness.spawn(h))
        p=h.spawn(3);h.feed(h.wire(2,3));self.assertTrue(h.removed(p))
        for q in pointers:self.assertFalse(h.removed(q))
        for harness,token in pairs:h.feed(harness.wire(h,2,token))
        for q in pointers:self.assertTrue(h.removed(q))
        self.assertEqual(h.closed,0)

    def test_foreign_scope_membership_type_lifetime_and_malformed_control(self):
        for kwargs in (dict(session=6),dict(owner=1000008),dict(source=1000008),dict(target=50000002)):
            h=PashatHarness();p=h.spawn(1);h.feed(h.wire(2,1,**kwargs))
            self.assertFalse(h.removed(p));self.assertEqual(h.closed,0)
        for offset,value in ((0,0x510658),(0x34,0),(0x90,1000008),(0x94,50000002)):
            h=PashatHarness();p=h.spawn(1);h.c.put(p+offset,value);h.feed(h.wire(2,1))
            self.assertFalse(h.removed(p));self.assertFalse(any(r[0] for r in h.slots()))
        h=PashatHarness();p=h.spawn(1);h.c.put(patch.PASHAT_STATE_VA+arrows.SLOTS+12,0x70000000)
        h.feed(h.wire(2,1));self.assertFalse(h.removed(p))
        h=PashatHarness();p=h.spawn(1);h.c.reading=False;h.c.call(0x4959e0,p,[1])
        self.assertFalse(any(r[0] for r in h.slots()))
        h=PashatHarness()
        for b in h.wire(1,1):h.feed(bytes([b]))
        ProjectileHarness.spawn(h);p=h.spawn();self.assertIn(h.binding(1,p),h.slots())
        for offset,value in ((4,b"\x04"),(6,b"\0"),(7,b"\1"),(16,bytes(4)),(28,bytes(4)),(32,b"\1")):
            h=PashatHarness();body=bytearray(h.wire(1,1)[5:]);body[offset:offset+len(value)]=value
            h.feed(frame(b"#",body));self.assertEqual(h.closed,1)
        h=PashatHarness();h.feed(h.wire(1,1)+h.wire(1,2));self.assertEqual(h.closed,1)

class PashatWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=fireball.FireballTests.setUp
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=controls1.ProjectileControlTests.pose
    target_hp=fireball.FireballTests.target_hp
    @contextmanager
    def running(self,flags=FLAGS):
        with fireball.FireballTests.running(self,flags):yield
    def cast(self,ability=1240):
        c=self.state["character"]
        return self.packet(fireball.action(self.target["wire_id"],c["x"],c["y"]).replace(struct.pack("<H",1040),struct.pack("<H",ability)))
    def launch(self):
        self.cast();self.assertEqual(self.state["casting_target"],self.target["wire_id"])
        return self.tick(.661)
    def impact(self):
        frames=[]
        for _ in range(35):frames+=self.tick(.066)["frames"]
        return dict(frames=frames)
    def test_actual_mana_damage_separate_growth_native_event_and_reload(self):
        self.sql("UPDATE knowledge_progress SET experience=169 WHERE knowledge_id=13")
        with self.running():
            before=self.state["character"];self.cast();self.cast();self.tick(.659)
            self.assertEqual(self.state["character"]["mp"],before["mp"])
            out=self.tick(.002);self.assertEqual(len(controls(out)),1)
            row=controls(out)[0];self.assertEqual(row,(b"PFX5",5,1,0,7,before["object_id"],1,before["object_id"],self.target["wire_id"],1240,0))
            needle=struct.pack("<IBI",before["object_id"],0x18,98).hex()
            self.assertTrue(any(needle in f for f in out["frames"]))
            out=self.impact();self.assertEqual([r[2] for r in controls(out)],[3])
            self.assertIn(40-self.target_hp(),range(7,15));after=self.state["character"]
            self.assertEqual(after["knowledge_xp"][13],170);self.assertEqual(after["knowledge_xp"][3],100)
            self.assertEqual(after["mp"],before["mp"]-10)
            self.assertEqual(after["base_points"],[28,34,40,40])
        with self.running():
            self.assertEqual(self.state["character"]["knowledge_xp"],after["knowledge_xp"])
            self.assertEqual(self.state["projectiles"],0)
    def test_guarded_runtime_mana_knowledge_and_interrupted_windup(self):
        with self.running(FLAGS[:-3]+("--session","7")):
            before=self.snapshot();self.cast();self.tick(2);self.assertEqual(self.snapshot(),before)
        for mp,xp in ((9,100),(10,0)):
            self.sql("UPDATE characters SET mp=?",(mp,));self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=13",(xp,))
            with self.running():
                before=self.snapshot();self.cast();self.tick(2);self.assertEqual(self.snapshot(),before)
        self.sql("UPDATE characters SET mp=40");self.sql("UPDATE knowledge_progress SET experience=100 WHERE knowledge_id=13")
        with self.running():
            self.cast();self.pose(4200,3696);self.tick(1);self.assertEqual(self.state["projectiles"],0)
            self.assertEqual(self.state["character"]["mp"],40)
    def test_expiry_map_cancel_disconnect_and_failed_debit(self):
        with self.running():
            mp=self.state["character"]["mp"];self.launch();out=self.tick(6.1)
            self.assertEqual([r[2] for r in controls(out)],[2]);self.assertEqual(self.target_hp(),40)
            self.assertEqual(self.state["character"]["mp"],mp-10)
            self.launch();out=self.ok("command",text="travel L12")
            self.assertEqual([r[2] for r in controls(out)],[2]);self.packet(READY)
        self.sql("UPDATE characters SET map='K07',x=4208,y=3696,mp=40")
        with self.running():self.launch();mp=self.state["character"]["mp"]
        with self.running():
            self.assertEqual(self.state["projectiles"],0);self.assertEqual(self.state["character"]["mp"],mp)
            self.sql("CREATE TRIGGER fail_mp BEFORE UPDATE OF mp ON characters BEGIN SELECT RAISE(ABORT,'mp'); END")
            before=self.snapshot();self.cast();self.now+=.7
            self.assertIn("error",self.request("tick"));self.assertEqual(self.snapshot(),before)
            self.sql("DROP TRIGGER fail_mp")

    def test_mixed_schools_keep_cost_growth_and_permits_separate(self):
        with self.running():
            before=self.state["character"];self.cast(1040);one=self.tick(.661)
            self.assertEqual([r[2] for r in controls1.controls(one["frames"])],[1])
            self.tick(.35);self.cast();two=self.tick(.661)
            self.assertEqual([r[2] for r in controls(two)],[1]);out=self.impact()
            self.assertEqual(self.state["character"]["mp"],before["mp"]-20)
            self.assertEqual([self.state["character"]["knowledge_xp"][k] for k in (3,13)],[101,101])
            self.assertIn(40-self.target_hp(),range(17,33))
            self.assertEqual(self.state["projectiles"],0)
    def test_failed_late_growth_rolls_back_damage_and_drops_permit(self):
        with self.running():
            self.launch()
            self.sql("CREATE TRIGGER fail_xp BEFORE UPDATE ON knowledge_progress WHEN NEW.knowledge_id=13 BEGIN SELECT RAISE(ABORT,'xp'); END")
            failed=False
            for _ in range(40):
                before=self.snapshot();self.now+=.066;result=self.request("tick")
                if "error" in result:
                    self.assertEqual(self.snapshot(),before);failed=True;break
            self.assertTrue(failed);self.sql("DROP TRIGGER fail_xp")
            self.ok("state");self.assertEqual(self.state["projectiles"],0)
            xp=self.state["character"]["knowledge_xp"][13];hp=self.target_hp()
            self.tick(.066);self.assertEqual(self.target_hp(),hp)
            self.assertEqual(self.state["character"]["knowledge_xp"][13],xp)
    def test_rust_arm_and_cancel_control_the_original_pashat_effect(self):
        with self.running():
            h=PashatHarness();c=h.c;player=self.state["character"]
            target=next(t for t in self.state["targets"] if t["wire_id"]==self.target["wire_id"])
            h.player["object_id"]=player["object_id"];c.put(h.owner+0x48,player["object_id"])
            c.put(0x533510,player["object_id"]);c.call(0x4c2b00,0x58dd1c,[h.owner])
            h.animal["object_id"]=target["wire_id"];c.put(h.target+0x48,target["wire_id"])
            c.put(h.target+4,target["x"]);c.put(h.target+8,target["y"])
            c.call(0x4c2b00,0x58dd1c,[h.target])
            needle=struct.pack("<IBI",player["object_id"],24,98)
            for raw in self.launch()["frames"]:
                wire=bytes.fromhex(raw)
                if controls(dict(frames=[raw])) or needle in wire:h.feed(wire)
            self.assertEqual(len(h.effects),1);pointer=h.effects[0]
            self.assertEqual(c.get(pointer),0x5106b8);self.assertIn(h.binding(1,pointer),h.slots())
            h.tick(2)
            for raw in self.tick(6.1)["frames"]:
                if controls(dict(frames=[raw])):h.feed(bytes.fromhex(raw))
            self.assertTrue(h.removed(pointer));self.assertEqual(h.closed,0)
            self.assertFalse(any(r[0] for r in h.slots()))

class PashatProgressionTests(recovery.MageProgressionTests):
    knowledge=13
    ability=1240
    race=4
    extra_flags=("--pashat-spells",)

import test_meditation as meditation

class PashatTcpTests(unittest.TestCase):
    setUpClass=recovery.RecoveryTcpTests.__dict__["setUpClass"]
    setUp=recovery.RecoveryTcpTests.setUp
    server=recovery.RecoveryTcpTests.server
    connected=recovery.RecoveryTcpTests.connected
    exchange=recovery.RecoveryTcpTests.exchange
    enter=meditation.MeditationTcpTests.enter
    sql=meditation.MeditationTcpTests.sql
    snapshot=recovery.RecoveryTcpTests.snapshot
    def collect(self,sock,token,op):
        raw=[]
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            raw.extend(self.exchange(sock))
            records=[struct.unpack("<4sHBB7I",r[5:]) for r in raw if r[5:9]==b"PFX5"]
            if any(r[2]==op and r[6]==token for r in records):return raw,records
        self.fail("Pashat control timeout")
    def test_real_tcp_duplicate_impact_restart_and_old_client_gate(self):
        self.store.claim_grant(self.character["id"])
        with self.server(level=16),self.connected() as sock:
            self.assertTrue(self.ready["client_features"]["pashat"])
            self.enter(sock);target=self.sql("SELECT wire_id FROM encounters WHERE spawn_key='K07/fowl/01'")[0][0]
            mp=self.sql("SELECT mp FROM characters")[0][0]
            action=fireball.action(target).replace(struct.pack("<H",1040),struct.pack("<H",1240))
            self.exchange(sock,action);self.exchange(sock,action)
            raw,records=self.collect(sock,1,3)
            self.assertEqual([r[2] for r in records],[1,3])
            self.assertEqual(self.sql("SELECT mp FROM characters"),[(mp-10,)])
            self.assertEqual(self.sql("SELECT knowledge_id,experience FROM knowledge_progress WHERE knowledge_id IN (3,13) ORDER BY knowledge_id"),[(3,100),(13,101)])
            self.assertIn(40-self.sql("SELECT hp FROM encounters WHERE wire_id=?",(target,))[0][0],range(7,15))
            xp=self.sql("SELECT experience FROM knowledge_progress WHERE knowledge_id=13")
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);self.assertEqual(self.sql("SELECT experience FROM knowledge_progress WHERE knowledge_id=13"),xp)
            self.assertEqual(self.sql("SELECT mp FROM characters"),[(mp-10,)])
        with self.server(level=15),self.connected() as sock:
            self.enter(sock);before=self.snapshot();self.exchange(sock,action)
            time.sleep(.75);self.exchange(sock);self.assertEqual(self.snapshot(),before)

