"""Version 1.2.0: original Slime/Zombie loot and atomic infection progression."""
from contextlib import closing,contextmanager
import hashlib,json,sqlite3,struct,subprocess,unittest
import test_frontier_native as native
import test_frontier_hunting as frontier
import test_ailments as ailments
import test_rust_migration as migration
import test_dungeon_campaign as campaign
import test_fireball as fireball
import test_rust_server as tcp
import test_nutrition as nutrition
import test_regional_hunting as regional
import test_dungeon_navigation as navigation
from arcane.skill_rules import EXPERIENCE
from test_native_menu import body_request,intent_request
import test_rust_compat as compatibility
import test_native_protocol as protocol
from arcane import client_frontier_patch as patch,client_loot_shop_patch as loot
from arcane.client_image import verify_windows_image_bytes
from arcane.world_protocol import event,batch,UNASSIGNED_ID
from arcane.arcane_protocol import frame
from prepare_runtime import SOURCE,build_client
from probe_skill_integration import prepared
from test_rust_world import READY,pickup,place
from test_local_world import target_action
from test_cat_soul import cat_action
from shop_coin_probe import render_numbers
from shop_refresh_probe import NPC

FLAGS=(*frontier.FLAGS,"--infected-hunt")
SPECIES=((169,2030,16,4,5),(167,2037,47,7,15))

class InfectedHarness(native.FrontierHarness):
    def __init__(self,definition=2030):
        super().__init__(definition)
        self.c.uc.mem_write(loot.CODE_VA,patch.section(True,True))
        self.c.uc.ctl_remove_cache(loot.CODE_VA,loot.CODE_VA+loot.CODE_SIZE)
    def clear_cursor(self):
        self.feed(batch(self.player,[event(self.player,0x20,struct.pack("<5I",
            UNASSIGNED_ID,UNASSIGNED_ID,d,1,self.player)) for d in (2030,2031,2033,2035,2037,2054,2061)]))

class InfectedNativeTests(unittest.TestCase):
    setUpClass=classmethod(compatibility.RustCompatibilityTests.setUpClass.__func__)
    rust=nutrition.NutritionContractsTests.rust
    def harness(self):return InfectedHarness()
    test_owned_single_item_guards=native.FrontierClientTests.test_owned_single_item_guards

    def test_exact_image_and_original_prices_selection_cleanup(self):
        raw,manifest=build_client((SOURCE/"Main.exe").read_bytes(),equipment_sale=True,frontier=True,infected=True)
        self.assertTrue(manifest["infected"]);patch.verify_infected_patch(raw);verify_windows_image_bytes(raw)
        with self.assertRaises(ValueError):patch.verify_frontier_patch(raw)
        with self.assertRaises(ValueError):build_client((SOURCE/"Main.exe").read_bytes(),infected=True)
        for offset in (loot.CODE_RAW,loot.CODE_RAW+loot.CODE_SIZE-1,loot.SECTION_HEADER,len(raw)-1):
            bad=bytearray(raw);bad[offset]^=1
            with self.assertRaises(ValueError):patch.verify_infected_patch(bad)
        for definition,price in ((2030,5),(2037,15)):
            old=native.FrontierHarness(definition);old.issue();old.select();old.requests.clear();old.confirm()
            self.assertEqual(old.requests,[])
            h=InfectedHarness(definition);h.issue();h.select()
            shown=render_numbers(h.c,h.ui,0x42ff3a,0x43008d)
            self.assertEqual([r[3] for r in shown if r[0]=="0x42a110" and r[1] in (0x109,0x108)],[price]*2)
            h.requests.clear();h.confirm();h.confirm()
            self.assertEqual(h.requests,[struct.pack("<IB5I",0x222,1,h.loot_id,1,definition,1,h.c.get(NPC+0x48))])
            h.feed(h.sale_control(2,revision=2,gold=750+price));h.clear_cursor()
            h.feed(batch(h.player,[event(h.player,0x22,struct.pack("<I",h.loot_id))]))
            h.feed(h.sale_control(3,revision=2,gold=750+price))
            self.assertEqual(h.phase(),0);self.assertEqual(h.c.get(h.player_bag+8),0)
            for offset in (0x12e8,0x12f0,0x1800):self.assertEqual(h.c.get(h.ui+offset),0)

    def test_original_full_and_live_material_without_anatomy_germ(self):
        for definition in (2030,2037):
            for container,slot in ((0,0),(0,41),(2,0),(2,20)):
                ch=protocol.NativeProtocolTests().character()
                item=dict(wire_id=100000000+definition,definition_id=definition,quantity=1,container=container,slot=slot,color=0)
                ch["items"]=[item]
                raw=bytes.fromhex(self.rust([dict(op="player",character=ch,preview=False)])[0])
                c,_=prepared(ch,raw);self.assertEqual(c.write_actor(),raw)
                if container==0 and slot==0:
                    empty=dict(ch,items=[])
                    initial=bytes.fromhex(self.rust([dict(op="player",character=empty,preview=False)])[0])
                    c,_=prepared(empty,initial)
                    wire=bytes.fromhex(self.rust([dict(op="live_item_add",player=ch["object_id"],item=item)])[0])
                    c.dispatch(ch["object_id"],[wire]);self.assertEqual(c.write_actor(),raw)

class InfectionMigrationTests(unittest.TestCase):
    setUpClass=frontier.FrontierMigrationTests.__dict__["setUpClass"]
    setUp=frontier.FrontierMigrationTests.setUp
    seed=frontier.FrontierMigrationTests.seed
    filled=frontier.FrontierMigrationTests.filled
    store=frontier.FrontierMigrationTests.store
    run_command=frontier.FrontierMigrationTests.run_command
    check_backup=frontier.FrontierMigrationTests.check_backup

    def test_old_saves_and_all_child_rows_preserved(self):
        for version,command in ((0,None),(1,None),(7,None),(13,"regional"),(24,"frontier"),(25,"ailment")):
            self.path=self.root/str(version)/"save.sqlite3"
            if version:
                self.seed(min(version,7))
                if command:self.run_command("migrate-"+command+"-store")
            before=migration.snapshot(self.path,schema=True) if version else None
            result=self.run_command("migrate-infected-store")
            self.assertEqual((result["from_version"],result["to_version"]),(version,26))
            if before:self.check_backup(result["backup"],before)
            after=migration.snapshot(self.path,schema=True)
            if version>=24:
                for key in before:
                    if key not in ("schema","user_version"):self.assertEqual(before[key],after[key],key)
            for command in ("migrate-infected-store","migrate-ailment-store","migrate-frontier-store","migrate-store"):
                self.assertIsNone(self.run_command(command)["backup"])
            self.assertEqual(migration.snapshot(self.path,schema=True),after)
        self.path=self.root/"filled"/"save.sqlite3";self.filled();self.run_command("migrate-ailment-store")
        before=migration.snapshot(self.path,schema=True)
        result=self.run_command("migrate-infected-store");self.check_backup(result["backup"],before)
        after=migration.snapshot(self.path,schema=True)
        for key in before:
            if key not in ("schema","user_version"):self.assertEqual(before[key],after[key],key)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
            for kind in (167,169):db.execute("UPDATE corpses SET definition_id=?",(kind,))
            for kind in (2030,2037):db.execute("UPDATE kill_claims SET drop_definition=?",(kind,))
            db.rollback()

    def test_failed_ddl_and_custom_child_schema_are_atomic(self):
        for index,sql in enumerate(("CREATE TABLE poison_timers(blocked INTEGER)",
            "CREATE TABLE kill_claims_v13(blocked INTEGER)","PRAGMA user_version=26",
            "CREATE INDEX custom ON medicine_loot(owner_id)","ALTER TABLE corpses ADD COLUMN extra INTEGER",
            "CREATE TRIGGER extra AFTER DELETE ON kill_claims BEGIN SELECT 1; END")):
            self.path=self.root/str(index)/"save.sqlite3";self.filled();self.run_command("migrate-ailment-store")
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True);raw=hashlib.sha256(self.path.read_bytes()).hexdigest()
            self.run_command("migrate-infected-store",success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
            self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),raw)

class InfectionStoreTests(unittest.TestCase):
    setUpClass=ailments.AilmentStoreTests.__dict__["setUpClass"]
    seed=ailments.AilmentStoreTests.seed
    run_command=ailments.AilmentStoreTests.run_command
    store=ailments.AilmentStoreTests.store
    sql=ailments.AilmentStoreTests.sql
    saved=ailments.AilmentStoreTests.saved
    snapshot=ailments.AilmentStoreTests.snapshot
    level=ailments.AilmentStoreTests.level
    use=ailments.AilmentStoreTests.use
    afflict=ailments.AilmentStoreTests.afflict
    cure_item=ailments.AilmentStoreTests.cure_item
    def setUp(self):
        migration.RustMigrationTests.setUp(self);self.seed();self.run_command("migrate-infected-store")
        self.sql("UPDATE characters SET hp=30")
    def tick(self,now,**changes):
        r=dict(op="ailment_tick",owner=1,revision=self.saved()["revision"],epoch_ms=now);r.update(changes)
        return self.store(r)[0]

    def test_bounded_poison_replay_clock_and_offline_expiry(self):
        self.assertIn("ok",self.afflict(509))
        timer=self.sql("SELECT * FROM poison_timers");self.assertEqual(timer,[(1,1030000,1003000)])
        self.assertEqual(self.tick(1002999),{"ok":None});self.assertEqual(self.saved()["hp"],30)
        self.assertIn("ok",self.afflict(509,now=1002000));self.assertEqual(self.sql("SELECT * FROM poison_timers"),timer)
        c=self.tick(1003000)["ok"];self.assertEqual(c["hp"],29)
        before=self.snapshot()
        self.assertEqual(self.tick(1003000),{"ok":None});self.assertEqual(self.snapshot(),before)
        self.assertIn("error",self.tick(1002999));self.assertEqual(self.snapshot(),before)
        self.assertIn("error",self.tick(1006000,revision=c["revision"]-1));self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.tick(1029999)["ok"]["hp"],28) # no eight-tick catch-up
        self.assertEqual(self.tick(1030000)["ok"]["hp"],28)
        self.assertFalse(self.saved()["nutrition"].get("poisoned",False));self.assertEqual(self.sql("SELECT * FROM poison_timers"),[])
        self.assertEqual(self.tick(999999999),{"ok":None})
        self.afflict(509,now=1040000);self.sql("UPDATE characters SET hp=1")
        self.assertEqual(self.tick(1043000)["ok"]["hp"],1)
        self.assertEqual(self.tick(1070000)["ok"]["hp"],1)

    def test_cure_cleanup_and_failed_final_write_rollback(self):
        self.afflict(493);self.afflict(509);self.level(41)
        self.sql("CREATE TRIGGER fail_tick BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'revision'); END")
        before=self.snapshot();self.assertIn("error",self.tick(1003000));self.assertEqual(self.snapshot(),before)
        self.assertIn("error",self.use(1204,self.saved()["object_id"],now=1000000));self.assertEqual(self.snapshot(),before)
        self.sql("DROP TRIGGER fail_tick")
        self.assertIn("ok",self.use(1204,self.saved()["object_id"],now=1000000))
        self.assertEqual(self.sql("SELECT * FROM poison_timers"),[]);self.assertTrue(self.saved()["nutrition"]["typhoid"])
        self.assertIn("ok",self.use(1203,self.saved()["object_id"],now=1000000))
        self.assertFalse(self.saved()["nutrition"].get("typhoid",False))

    def test_counter_hit_status_failure_and_overflow_roll_back_entire_attack(self):
        target=next(r for r in self.store(dict(op="ensure_encounters",owner=1,map="K08"))[0]["ok"] if r["definition_id"]==169)
        self.sql("UPDATE characters SET map='K08',x=?,y=?,battle_mode=1",(target["x"],target["y"]))
        def attack(now=1000000):
            return self.store(dict(op="attack",owner=1,revision=self.saved()["revision"],
                target_id=target["wire_id"],target_revision=target["revision"],epoch_ms=now))[0]
        self.sql("CREATE TRIGGER fail_infection BEFORE INSERT ON character_ailments BEGIN SELECT RAISE(ABORT,'infection'); END")
        before=self.snapshot();self.assertIn("error",attack());self.assertEqual(self.snapshot(),before)
        self.sql("DROP TRIGGER fail_infection");before=self.snapshot()
        self.assertIn("error",attack(9223372036854775807));self.assertEqual(self.snapshot(),before)
        result=attack()["ok"];self.assertTrue(result[0]["nutrition"]["poisoned"])
        self.assertEqual(self.sql("SELECT * FROM poison_timers"),[(1,1030000,1003000)])
        before=self.snapshot();self.assertIn("error",attack());self.assertEqual(self.snapshot(),before)

    def test_v25_poison_lazily_acquires_bounded_lifetime(self):
        self.path=self.path.with_name("v25.sqlite3");self.seed();self.run_command("migrate-ailment-store")
        self.afflict(509);self.run_command("migrate-infected-store")
        self.assertEqual(self.sql("SELECT * FROM poison_timers"),[])
        hp=self.saved()["hp"];c=self.tick(2000000)["ok"];self.assertEqual(c["hp"],hp)
        self.assertEqual(self.sql("SELECT * FROM poison_timers"),[(1,2030000,2003000)])
        self.assertEqual(self.tick(9999999)["ok"]["hp"],hp)

class InfectedWorldTests(unittest.TestCase):
    setUpClass=frontier.FrontierWorldTests.__dict__["setUpClass"]
    store=frontier.FrontierWorldTests.store
    sql=frontier.FrontierWorldTests.sql
    snapshot=frontier.FrontierWorldTests.snapshot
    ok=frontier.FrontierWorldTests.ok
    packet=frontier.FrontierWorldTests.packet
    tick=frontier.FrontierWorldTests.tick
    choose=frontier.FrontierWorldTests.choose
    pose=frontier.FrontierWorldTests.pose
    brain=frontier.FrontierWorldTests.brain
    target_state=frontier.FrontierWorldTests.target_state
    corpse=frontier.FrontierWorldTests.corpse
    take=frontier.FrontierWorldTests.take
    offer=frontier.FrontierEconomyTests.offer
    request_sale=frontier.FrontierEconomyTests.request_sale
    to_james=frontier.FrontierEconomyTests.to_james
    ack=frontier.FrontierEconomyTests.ack
    def setUp(self):
        frontier.FrontierWorldTests.setUp(self)
        self.old_rows=list(self.rows)
        result=subprocess.run([str(campaign.SERVER),"migrate-infected-store","--save",str(self.path)],
            capture_output=True,text=True,encoding="utf-8",timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.rows=[]
        for name in frontier.MAPS:self.rows+=self.store(dict(op="ensure_encounters",owner=1,map=name))[0]["ok"]
        self.npcs={r["npc_key"]:r for r in self.store(dict(op="npcs",owner=1,map="K07"))[0]["ok"]}
        self.npc=self.npcs["K07/general_store"]
    @contextmanager
    def running(self,flags=FLAGS):
        with fireball.FireballTests.running(self,flags):yield

    def test_additive_spawns_old_mode_and_invalid_partial_population(self):
        self.assertEqual(len(self.rows),12)
        self.assertEqual([r for r in self.rows if r["definition_id"] not in (167,169)],self.old_rows)
        self.choose(169)
        with self.running(frontier.FLAGS):
            self.assertEqual(len(self.state["targets"]),4)
            self.assertTrue(all(r["definition_id"] not in (167,169) for r in self.state["targets"]))
        self.sql("DELETE FROM encounters WHERE spawn_key='K08/slime/01'")
        before=self.snapshot();self.assertIn("error",self.store(dict(op="ensure_encounters",owner=1,map="K08"))[0])
        self.assertEqual(self.snapshot(),before)

    def test_real_ai_hit_applies_status_and_collapse_clears(self):
        for kind,_,_,damage,_ in SPECIES:
            self.choose(kind);self.sql("UPDATE characters SET hp=60")
            with self.running():
                self.tick(0);hp=self.state["character"]["hp"]
                for _ in range(80):
                    self.tick(.066)
                    if self.state["character"]["hp"]<hp:break
                c=self.state["character"];self.assertEqual(hp-c["hp"],damage)
                self.assertTrue(c["nutrition"]["poisoned" if kind==169 else "typhoid"])
                self.pose(self.target["x"]-700,self.target["y"])
                if kind==169:
                    self.tick(3.01);self.assertEqual(self.state["character"]["hp"],hp-damage-1)
            self.choose(kind);self.sql("UPDATE characters SET hp=1")
            with self.running():
                self.tick(0)
                for _ in range(80):
                    self.tick(.066)
                    if self.state["character"]["map"]=="K07":break
                c=self.state["character"];self.assertEqual(c["map"],"K07")
                self.assertFalse(c["nutrition"].get("poisoned",False));self.assertFalse(c["nutrition"].get("typhoid",False))
                self.assertEqual(self.sql("SELECT * FROM poison_timers"),[])

    def test_poison_interrupt_reason_once_then_paid_cure_completes(self):
        self.choose(169);self.sql("UPDATE characters SET hp=60")
        self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=11",(EXPERIENCE[41],))
        with self.running():
            self.tick(0);hp=self.state["character"]["hp"];notices=[]
            for _ in range(80):
                out=self.tick(.066);notices.extend(out["frames"])
                if self.state["character"]["hp"]<hp:break
            needle="독에 걸렸습니다.".encode("cp949").hex()
            self.assertEqual("".join(notices).count(needle),1)
            self.pose(self.target["x"]-700,self.target["y"])
            due=self.sql("SELECT next_tick_epoch_ms FROM poison_timers")[0][0]
            self.now=100+(due-1000000-500)/1000
            def cast():
                c=self.state["character"];raw=cat_action(args=((7,1204),(5,c["object_id"])))
                return self.packet(raw[:4]+struct.pack("<HH",c["x"],c["y"])+raw[8:])
            xp=self.state["character"]["knowledge_xp"][11];cast()
            self.assertEqual(self.state.get("medicine_cast"),1204)
            out=self.tick(.501);needle="독 피해로 시전이 중단되었습니다.".encode("cp949").hex()
            self.assertEqual("".join(out["frames"]).count(needle),1)
            self.assertIsNone(self.state.get("medicine_cast"))
            self.assertEqual(self.state["character"]["knowledge_xp"][11],xp)
            self.assertNotIn(needle,"".join(self.tick(0)["frames"]))
            cast();self.tick(1.001)
            self.assertFalse(self.state["character"]["nutrition"].get("poisoned",False))
            self.assertEqual(self.state["character"]["knowledge_xp"][11],xp+5)
            self.assertEqual(self.sql("SELECT * FROM poison_timers"),[])

    def test_both_drops_native_sale_and_failed_receipt(self):
        for (kind,drop,xp,_,price),name in zip(SPECIES,frontier.MAPS):
            self.choose(kind,name,hp=1)
            with self.running():
                old=self.state["character"]["experience"];self.ok("attack",target=self.target["wire_id"])
                self.assertEqual(self.state["character"]["experience"],old+xp)
                item=self.take(drop);self.assertIsNone(next(i for i in self.state["character"]["items"] if i["wire_id"]==item).get("germ"))
                self.to_james();q,reply=self.offer();gold=self.state["character"]["gold"]
                h=InfectedHarness(drop);h.c.put(h.loot+0x48,item);h.c.call(0x4c2b00,0x58dd1c,[h.loot])
                h.identity(self.state["character"]["object_id"],self.npc["wire_id"]);h.wallet(gold,q["revision"]);h.open_sale()
                for raw in reply["frames"]:h.feed(bytes.fromhex(raw))
                h.select();h.confirm();request=h.requests[-1];self.assertEqual(request,self.request_sale(q,drop))
                self.sql("CREATE TRIGGER fail_sale BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'sale'); END")
                before=self.snapshot();self.assertIn("error",self.request("packet",hex=request.hex()));self.assertEqual(self.snapshot(),before)
                self.sql("DROP TRIGGER fail_sale")
            with self.running():
                self.to_james();q,_=self.offer();request=self.request_sale(q,drop);self.packet(request)
                self.assertEqual(self.state["character"]["gold"],gold+price)
                before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.sql("SELECT unit_price,gold_delta FROM trade_receipts WHERE definition_id=?",(drop,)),[(price,price)])


class InfectedTcpTests(unittest.TestCase):
    setUpClass=frontier.FrontierTcpTests.__dict__["setUpClass"]
    setUp=frontier.FrontierTcpTests.setUp
    server=frontier.FrontierTcpTests.server
    exchange=frontier.FrontierTcpTests.exchange
    enter=frontier.FrontierTcpTests.enter
    sql=frontier.FrontierTcpTests.sql
    snapshot=frontier.FrontierTcpTests.snapshot
    connected=frontier.FrontierTcpTests.connected
    lost_reply=frontier.FrontierTcpTests.lost_reply
    sale_offer=frontier.FrontierTcpTests.sale_offer
    roundtrip=frontier.FrontierTcpTests.roundtrip
    def test_slime_loot_sale_lost_reply_restart_old_image(self):
        self.roundtrip(169,2030,16,5,"K08","K08/slime/01",(4944,3152),level=14,previous=13,version=26,population=6)
    def test_zombie_loot_sale_lost_reply_restart_old_image(self):
        self.roundtrip(167,2037,47,15,"L11","L11/zombie/01",(4240,4816),level=14,previous=13,version=26,population=6)

class InfectedProgressionTests(unittest.TestCase):
    setUpClass=InfectedWorldTests.__dict__["setUpClass"]
    setUp=InfectedWorldTests.setUp
    sql=InfectedWorldTests.sql
    store=InfectedWorldTests.store
    ok=InfectedWorldTests.ok
    packet=InfectedWorldTests.packet
    tick=InfectedWorldTests.tick
    running=InfectedWorldTests.running
    pose=InfectedWorldTests.pose
    to_james=InfectedWorldTests.to_james
    offer=InfectedWorldTests.offer
    request_sale=InfectedWorldTests.request_sale
    ack=InfectedWorldTests.ack
    use=regional.RegionalProgressionTests.use
    rest=regional.RegionalProgressionTests.rest
    def hunt(self,key):
        drop=2030 if "/slime/" in key else 2037 if "/zombie/" in key else None
        regional.RegionalProgressionTests.hunt(self,key,drop)
    def test_earned_equipment_buys_cures_full_hp_hunts_and_sells_materials(self):
        # Position/time are simulated; no HP, gold, XP, drops or skill injection.
        regional.RegionalProgressionTests.exercise_progression(self,58)
        import test_magic_potion as potions
        with self.running():
            for name,key,drop,price,medicine,flag,maximum,entry in (
                ("K08","K08/slime/01",2030,5,192,"poisoned",80,(4144,2992)),
                ("L11","L11/zombie/01",2037,15,175,"typhoid",160,(4080,3856))):
                self.ok("command",text="home");self.packet(READY)
                self.npc=self.npcs["K07/pharmacist"]
                self.ok("command",text=f"tp {self.npc['x']} {self.npc['y']}");self.packet(READY)
                quantity=5-sum(i["quantity"] for i in self.state["character"]["items"] if i["definition_id"]==191)
                if quantity:
                    q,_=potions.MagicPotionShopTests.offer(self)
                    potions.MagicPotionShopTests.purchase(self,q,definition=191,quantity=quantity);self.ack()
                self.packet(target_action(2,self.npc["wire_id"]))
                self.packet(body_request(ailments.KEYS[medicine]))
                self.packet(intent_request(self.state["native"]["intent"]["token"]))
                self.packet(struct.pack("<I",0x383))
                self.ok("command",text="travel "+name.lower());self.packet(READY);self.rest(*entry)
                target=next(t for t in self.state["targets"] if t["spawn_key"]==key)
                self.assertEqual((target["hp"],target["max_hp"]),(maximum,maximum))
                self.hunt(key)
                self.assertTrue(self.state["character"]["nutrition"].get(flag,False))
                # Escape the living neighbours before using the normally bought remedy.
                self.pose(*entry)
                item=next(i for i in self.state["character"]["items"] if i["definition_id"]==medicine)
                self.use(item);self.assertFalse(self.state["character"]["nutrition"].get(flag,False))
                if medicine==192:self.assertEqual(self.sql("SELECT * FROM poison_timers"),[])
                self.npc=self.npcs["K07/general_store"];self.to_james()
                gold=self.state["character"]["gold"];q,_=self.offer()
                self.packet(self.request_sale(q,drop));self.ack()
                self.assertEqual(self.state["character"]["gold"],gold+price)
            self.assertEqual(self.sql("SELECT gold FROM characters"),[(750+self.sql("SELECT sum(gold_delta) FROM trade_receipts")[0][0],)])
            saved=(self.state["character"]["gold"],self.state["character"]["knowledge_xp"],self.state["character"]["base_points"])
            print("Infected progression: earned short sword; full HP Slime/Zombie; paid remedies, loot and sales; gold="+str(saved[0]))
        with self.running():
            self.assertEqual((self.state["character"]["gold"],self.state["character"]["knowledge_xp"],self.state["character"]["base_points"]),saved)
            self.assertFalse(self.state["character"]["nutrition"].get("poisoned",False))
            self.assertFalse(self.state["character"]["nutrition"].get("typhoid",False))


class InfectedNavigationTests(unittest.TestCase):
    setUpClass=navigation.FrontierNavigationTests.__dict__["setUpClass"]
    session=navigation.FrontierNavigationTests.session
    run_fields=navigation.FrontierNavigationTests.run_fields
    arguments=navigation.FrontierNavigationTests.arguments
    connected_route=navigation.FrontierNavigationTests.connected_route
    ANCHORS={"K08":[(4144,2992),(4944,3152),(4304,3952)],
             "L11":[(4080,3856),(4880,4016),(4240,4816)]}
    test_new_homes_and_routes_match_native_collision=navigation.FrontierNavigationTests.test_hunting_routes_against_native_collision

if __name__=="__main__":unittest.main()


