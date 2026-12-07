"""Version 1.1.0: original MartialArt growth and ordinary unarmed progression.
Temporary stores and simulated position/time; no game GUI or actual saves.
"""
from contextlib import contextmanager
import copy,json,struct,subprocess,sys,time,unittest
import test_fireball as fireball
import test_mana_recovery as recovery
import test_monster_ai as monsters
import test_pashat_fireball as pashat
from test_local_world import target_action
from test_rust_world import pickup,place
from arcane.skill_rules import EXPERIENCE,POINTS
from arcane.world_protocol import event
ROOT=fireball.ROOT

class MartialNativeTests(unittest.TestCase):
    def test_original_growth_and_specialist_caps_match_rust(self):
        sys.path.insert(0,str(ROOT/"inspection/astra-first-skill"))
        from probe_skill_integration import prepared,NativeProtocolTests,base_points
        rows=[];expected=[]
        for race in range(11):
            for stats in ([15,16,17,18],[90,90,90,80],[99,99,99,53]):
                ch=NativeProtocolTests().character();ch["appearance"][10]=race
                ch["appearance"][:4]=stats;ch["knowledge_xp"]=[100]*21
                c,ch=prepared(ch);before=list(map(int,base_points(c)))
                c.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",10,170))])
                rows.append(dict(op="melee_rules",knowledge=10,race=race,points=before,xp=160))
                expected.append(dict(ok=dict(cap=100 if race==4 else 50,growth=list(map(int,base_points(c))),advance=170)))
        for race,cap in ((4,100),(0,50)):
            for xp in (EXPERIENCE[cap]-5,EXPERIENCE[cap]):
                rows.append(dict(op="melee_rules",knowledge=10,race=race,points=[28,31,35,38],xp=xp))
                expected.append(dict(ok=dict(cap=cap,growth=[32,31,35,44],advance=EXPERIENCE[cap])))
        result=subprocess.run([str(ROOT/"arcane/rust/target/debug/arcane-compat.exe")],
            input="".join(json.dumps(r)+"\n" for r in rows),capture_output=True,text=True,encoding="utf-8",check=True,timeout=15)
        self.assertEqual([json.loads(l) for l in result.stdout.splitlines()],expected)

class MartialWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=fireball.FireballTests.setUp
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=monsters.MonsterWorldTests.pose
    @contextmanager
    def running(self,enabled=True,dynamic=False):
        flags=("--martial-growth",) if enabled else ()
        if dynamic:flags+=("--monster-ai",)
        with fireball.FireballTests.running(self,flags):yield
    def hit(self,target=None):
        c=self.state["character"]
        return self.packet(target_action(1,target or self.target["wire_id"],c["x"],c["y"]))
    def test_growth_packet_damage_duplicate_cooldown_and_reload(self):
        self.sql("UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=10")
        with self.running():
            before=copy.deepcopy(self.state["character"]);out=self.hit();after=self.state["character"]
            self.assertEqual(after["knowledge_xp"][10],170)
            for k in range(21):
                if k!=10:self.assertEqual(after["knowledge_xp"][k],before["knowledge_xp"][k])
            self.assertEqual(after["base_points"],[before["base_points"][i]+v for i,v in enumerate((4,0,0,6))])
            needle=event(before["object_id"],0x59,struct.pack("<BI",10,170))
            self.assertIn(needle,b"".join(bytes.fromhex(f) for f in out["frames"]))
            self.assertEqual(self.sql("SELECT hp FROM encounters WHERE wire_id=?",(self.target["wire_id"],)),[(40-7,)])
            saved=copy.deepcopy(after);snapshot=self.snapshot();self.hit();self.assertEqual(self.snapshot(),snapshot)
        with self.running():
            for key in ("knowledge_xp","base_points","hp","mp","items"):self.assertEqual(self.state["character"][key],saved[key])

    def test_failed_growth_and_late_damage_are_atomic_and_retry_once(self):
        self.sql("UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=10")
        with self.running():
            c=self.state["character"];request=target_action(1,self.target["wire_id"],c["x"],c["y"])
            for table in ("knowledge_progress","base_stat_progress","encounters","characters"):
                self.sql(f"CREATE TRIGGER fail_martial BEFORE UPDATE ON {table} BEGIN SELECT RAISE(ABORT,'martial'); END")
                before=self.snapshot();self.assertIn("error",self.request("packet",hex=request.hex()))
                self.assertEqual(self.snapshot(),before);self.sql("DROP TRIGGER fail_martial")
            self.hit();self.assertEqual(self.state["character"]["knowledge_xp"][10],170)
            before=self.snapshot();self.hit();self.assertEqual(self.snapshot(),before)

    def test_old_client_and_armed_attacks_keep_their_knowledge(self):
        with self.running(enabled=False):
            self.hit();self.assertEqual(self.state["character"]["knowledge_xp"][10],100)
        self.sql("INSERT INTO items VALUES(140000101,1,50,1,1,16,5,'local_quest_dagger_v1')")
        self.now+=1
        with self.running():
            self.hit();c=self.state["character"]
            self.assertEqual(c["knowledge_xp"][10],100);self.assertEqual(c["knowledge_xp"][18],110)

    def test_stat_sum_redistribution_clamps_mana_and_matches_original(self):
        points=[POINTS[80],POINTS[80],POINTS[100],POINTS[91]-1]
        self.sql("UPDATE base_stat_progress SET str_points=?,dex_points=?,int_points=?,sta_points=?",points)
        self.sql("UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=10")
        self.sql("UPDATE characters SET hp=360,mp=300")
        with self.running():
            before=copy.deepcopy(self.state["character"]);out=self.hit();after=self.state["character"]
            sys.path.insert(0,str(ROOT/"inspection/astra-first-skill"))
            from probe_skill_integration import prepared,base_points
            result=subprocess.run([str(ROOT/"arcane/rust/target/debug/arcane-compat.exe")],
                input=json.dumps(dict(op="player",character=before,preview=False))+"\n",
                capture_output=True,text=True,encoding="utf-8",check=True,timeout=15)
            c,ch=prepared(before,wire=bytes.fromhex(json.loads(result.stdout)["ok"]))
            c.dispatch(ch["object_id"],[event(ch["object_id"],0x59,struct.pack("<BI",10,170))])
            self.assertEqual(after["base_points"],list(map(int,base_points(c))))
            self.assertEqual(after["mp"],297)
            self.assertEqual(after["mp"],c.call(0x482a70,c.actor))
            self.assertLessEqual(after["hp"],before["hp"])
            self.assertEqual(after["knowledge_xp"][10],170)
            saved=copy.deepcopy(after)
        with self.running():
            for key in ("base_points","mp","hp","knowledge_xp"):self.assertEqual(self.state["character"][key],saved[key])

    def test_dead_character_cannot_gain_damage_or_experience(self):
        self.sql("UPDATE characters SET hp=0")
        with self.running():
            before=self.snapshot();c=self.state["character"]
            result=self.request("packet",hex=target_action(1,self.target["wire_id"],c["x"],c["y"]).hex())
            self.assertEqual(self.snapshot(),before)

    def test_invalid_or_out_of_range_target_has_no_growth(self):
        with self.running(dynamic=True):
            self.pose(3744,3696);before=self.snapshot()
            self.hit();self.assertEqual(self.snapshot(),before)
            self.hit(999999);self.assertEqual(self.snapshot(),before)

class MartialProgressionTests(unittest.TestCase):
    race=4
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=recovery.MageProgressionTests.setUp
    sql=fireball.FireballTests.sql
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=monsters.MonsterWorldTests.pose
    running=fireball.FireballTests.running
    def test_starting_fists_level_two_chicken_loot_and_reconnect(self):
        # Only travel/time are simulated. Initial resources, XP, gold and items
        # all come from normal character creation; no inventory/XP injection.
        hits=0
        with self.running(("--martial-growth","--monster-ai")):
            initial=copy.deepcopy(self.state["character"])
            self.assertEqual(initial["knowledge_xp"][10],100);self.assertEqual(initial["gold"],0)
            self.assertFalse(any(i["container"]==1 and i["slot"]==16 for i in initial["items"]))
            while not self.state["character"]["kills"]:
                self.assertLess(hits,15)
                target=next(t for t in self.state["targets"] if t["spawn_key"]=="K07/fowl/01")
                self.pose(target["x"]-32,target["y"]);c=self.state["character"]
                self.now+=.76;out=self.packet(target_action(1,target["wire_id"],c["x"],c["y"]));hits+=1
                self.assertGreater(self.state["character"]["hp"],0)
            c=self.state["character"];self.assertEqual(hits,8)
            self.assertEqual(c["knowledge_xp"][10],180);self.assertLess(c["knowledge_xp"][10],EXPERIENCE[3])
            for k in range(21):
                if k!=10:self.assertEqual(c["knowledge_xp"][k],100)
            drop=next(d for d in self.state["corpses"] if d["spawn_key"]=="K07/fowl/01")
            self.pose(drop["x"],drop["y"]);item=dict(wire_id=drop["loot_wire_id"],definition_id=135,quantity=1)
            self.packet(struct.pack("<II",0x32c,drop["wire_id"]))
            self.packet(pickup(item,drop["wire_id"]));self.packet(place(item,0,0,1))
            saved=copy.deepcopy(self.state["character"])
            self.assertIn(item["wire_id"],[i["wire_id"] for i in saved["items"]])
            self.assertEqual(saved["kills"],1);self.assertEqual(saved["gold"],0)
            print("Normal martial progression:",json.dumps(dict(hits=hits,kills=1,xp=180,hp=saved["hp"])),flush=True)
        with self.running(("--martial-growth","--monster-ai")):
            for key in ("knowledge_xp","base_points","hp","mp","kills","gold","items"):
                self.assertEqual(self.state["character"][key],saved[key],key)

class MartialTcpTests(unittest.TestCase):
    setUpClass=pashat.PashatTcpTests.__dict__["setUpClass"]
    setUp=pashat.PashatTcpTests.setUp
    server=pashat.PashatTcpTests.server
    connected=pashat.PashatTcpTests.connected
    exchange=pashat.PashatTcpTests.exchange
    enter=pashat.PashatTcpTests.enter
    sql=pashat.PashatTcpTests.sql
    def test_real_tcp_duplicate_hit_restart_and_legacy_gate(self):
        self.store.claim_grant(self.character["id"])
        with self.server(level=16),self.connected() as sock:
            self.enter(sock)
            target,x,y=self.sql("SELECT wire_id,x,y FROM encounters WHERE spawn_key='K07/fowl/01'")[0]
            self.exchange(sock,struct.pack("<Iiii",0x239,x-32,y,0))
            request=target_action(1,target,x-32,y);self.exchange(sock,request,request,fragmented=True)
            self.assertEqual(self.sql("SELECT experience FROM knowledge_progress WHERE knowledge_id=10"),[(110,)])
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);self.assertEqual(self.sql("SELECT experience FROM knowledge_progress WHERE knowledge_id=10"),[(110,)])
        with self.server(level=15),self.connected() as sock:
            self.enter(sock)
            self.exchange(sock,struct.pack("<Iiii",0x239,x-32,y,0));self.exchange(sock,request)
            self.assertEqual(self.sql("SELECT experience FROM knowledge_progress WHERE knowledge_id=10"),[(110,)])

if __name__=="__main__":unittest.main()
