"""Version 1.2.0: higher-potion catalog, additional stacks and atomic recovery."""
import contextlib,io,runpy,struct,unittest,json,subprocess
from pathlib import Path
import test_fireball as fireball
import test_nutrition as nutrition
import test_city_supply as city
import test_return_orbs as orbs
import test_native_protocol as protocol
import test_rust_compat as compatibility
from test_rust_world import READY,pickup,place
from test_local_world import target_action
from test_native_menu import body_request,intent_request,token_from_body
from probe_skill_integration import prepared
from arcane.skill_rules import POINTS

ROOT=Path(__file__).resolve().parents[1]
# Independent resource/price expectations from original property.inc and price getter.
POTIONS={194:("힐링포션",50,128,False),196:("매직포션",60,112,True),
         197:("상급힐링포션",95,192,False),199:("상급매직포션",110,168,True),
         200:("고급힐링포션",100,256,False),202:("고급매직포션",130,224,True),
         203:("최고급힐링포션",170,320,False),205:("최고급매직포션",180,280,True)}
FLAGS=(*orbs.FLAGS,"--higher-potions")
def title(d):
    name,price,_,_=POTIONS[d];return f"{name} ({price}골드)"
def category(d):return "상위 매직포션" if POTIONS[d][3] else "상위 힐링포션"

class HigherPotionNativeTests(unittest.TestCase):
    setUpClass=classmethod(compatibility.RustCompatibilityTests.setUpClass.__func__)
    rust=nutrition.NutritionContractsTests.rust
    compare=compatibility.RustCompatibilityTests.compare
    def test_original_full_live_inventory_and_stack_bounds(self):
        for definition in POTIONS:
            for container,slot,quantity in ((0,0,1),(0,41,5),(2,0,2),(2,20,5)):
                ch=protocol.NativeProtocolTests().character()
                item=dict(wire_id=100000000+definition,definition_id=definition,quantity=quantity,
                          container=container,slot=slot,color=0)
                ch["items"]=[item]
                raw=bytes.fromhex(self.rust([dict(op="player",character=ch,preview=False)])[0])
                c,_=prepared(ch,raw);self.assertEqual(c.write_actor(),raw)
                if container==0 and slot==0:
                    empty=dict(ch,items=[])
                    initial=bytes.fromhex(self.rust([dict(op="player",character=empty,preview=False)])[0])
                    c,_=prepared(empty,initial)
                    event=bytes.fromhex(self.rust([dict(op="live_item_add",player=ch["object_id"],item=item)])[0])
                    c.dispatch(ch["object_id"],[event]);self.assertEqual(c.write_actor(),raw)
                item["quantity"]=6
                self.compare([(dict(op="player",character=ch,preview=False),None)])

class HigherPotionWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    npc_id=nutrition.FoodMedicineWorldTests.npc_id
    goto_shop=nutrition.FoodMedicineWorldTests.goto_shop
    use=nutrition.FoodMedicineWorldTests.use
    item=orbs.ReturnOrbWorldTests.item
    def setUp(self):
        nutrition.NutritionWorldTests.setUp(self)
        self.sql("UPDATE characters SET gold=3000")
    def running(self,enabled=True):
        return fireball.FireballTests.running(self,FLAGS if enabled else orbs.FLAGS)
    def seed(self,d=194,quantity=5,container=0,slot=10):
        oid=100000900+d
        self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,1,?,?,?,?)",
                 (oid,d,quantity,container,slot))
        return oid
    def open(self,key="K07/pharmacist"):
        c=self.state["character"];npc=self.npc_id(key)
        return self.packet(target_action(2,npc,c["x"],c["y"]))
    def select(self,d,key="K07/pharmacist"):
        opening=self.open(key)
        self.assertIn("상위 힐링포션".encode("cp949").hex(),"".join(opening["frames"]))
        page=self.packet(body_request(category(d)))
        self.assertIn(title(d).encode("cp949").hex(),"".join(page["frames"]))
        body=self.packet(body_request(title(d)))
        return intent_request(token_from_body(bytes.fromhex("".join(body["frames"]))))
    def buy(self,d,key="K07/pharmacist"):
        before=self.state["character"]["gold"];request=self.select(d,key)
        out=self.packet(request);self.assertEqual(self.state["character"]["gold"],before-POTIONS[d][1])
        saved=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),saved)
        self.packet(struct.pack("<I",0x383));return out
    def test_all_prices_purchase_reconnect_and_four_city_catalogs(self):
        cities=(("K07","K07/pharmacist",2683,4701),("I09","I09/drugseller",5360,7120),
                ("M07","M07/karim",6887,7031),("L12","L12/jamie",3440,1872))
        with self.running():
            for n,d in enumerate(POTIONS):
                mapid,key,x,y=cities[n%4]
                if self.state["character"]["map"]!=mapid:self.ok("command",text="travel "+mapid);self.packet(READY)
                self.ok("command",text=f"tp {x} {y}");self.packet(READY)
                self.buy(d,key);self.assertEqual(self.item(d)["quantity"],1)
            saved=self.state["character"]
        with self.running():
            for key in ("gold","items","map"):self.assertEqual(self.state["character"][key],saved[key])
    def test_each_recovery_exact_resource_clamp_full_no_consume_bag_and_quick(self):
        for n,(d,(_,_,recovery,magic)) in enumerate(POTIONS.items()):
            with self.subTest(definition=d):
                self.setUp();oid=self.seed(d)
                self.sql("UPDATE base_stat_progress SET str_points=?,dex_points=?,int_points=?,sta_points=?",
                         [POINTS[x] for x in (80,70,100,100)])
                self.sql("UPDATE characters SET hp=1,mp=1")
                with self.running():
                    if n%2:
                        item=self.item(d);self.packet(pickup(item,self.state["character"]["object_id"]))
                        self.packet(place(item,2,20,1));self.assertEqual(self.item(d)["container"],2)
                    resource="mp" if magic else "hp";other="hp" if magic else "mp"
                    maximum=300 if magic else 600 # fixture race0 HP multiplier6
                    out=self.use(oid);c=self.state["character"]
                    self.assertEqual(c[resource],1+recovery);self.assertEqual(c[other],1)
                    self.assertEqual(self.item(d)["quantity"],4)
                    marker=struct.pack("<IBBh",c["object_id"],0x19,0x24 if magic else 0x23,1+recovery)
                    self.assertIn(marker.hex(),"".join(out["frames"]))
                    uses=1
                    while self.state["character"][resource]<maximum:self.use(oid);uses+=1
                    self.assertEqual(sum(i["quantity"] for i in self.state["character"]["items"] if i["wire_id"]==oid),5-uses)
                    before=self.snapshot();self.use(oid);self.assertEqual(self.snapshot(),before)
                    saved=self.state["character"]
                with self.running():
                    for key in ("hp","mp","items"):self.assertEqual(self.state["character"][key],saved[key])
    def test_last_item_deletion_and_failed_commit_preserve_every_table(self):
        oid=self.seed(205,quantity=1,container=2,slot=20);self.sql("UPDATE characters SET mp=1")
        with self.running():
            self.sql("CREATE TRIGGER fail_use BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'potion'); END")
            before=self.snapshot()
            result=self.request("packet",hex=nutrition.cat_action(args=((5,oid),)).hex())
            self.assertIn("error",result);self.assertEqual(self.snapshot(),before)
            self.sql("DROP TRIGGER fail_use")
            out=self.use(oid);self.assertNotIn(oid,[i["wire_id"] for i in self.state["character"]["items"]])
            self.assertIn(struct.pack("<IBI",self.character["object_id"],0x22,oid).hex(),"".join(out["frames"]))
            before=self.snapshot();self.use(oid);self.assertEqual(self.snapshot(),before)
    def test_purchase_full_refill_insufficient_gold_and_transaction_rollback(self):
        self.seed(quantity=4,container=2,slot=20)
        with self.running():
            self.goto_shop();self.buy(194);self.assertEqual(self.item(194)["quantity"],5)
            self.buy(194)
            self.assertEqual(sorted(i["quantity"] for i in self.state["character"]["items"] if i["definition_id"]==194),[1,5])
            request=self.select(196)
            self.sql("CREATE TRIGGER fail_buy BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'potion'); END")
            before=self.snapshot();result=self.request("packet",hex=request.hex())
            self.assertIn("error",result);self.assertEqual(self.snapshot(),before)
            self.sql("DROP TRIGGER fail_buy")
        self.sql("UPDATE characters SET gold=59")
        with self.running():
            self.goto_shop();request=self.select(196);before=self.snapshot();out=self.packet(request)
            self.assertEqual(self.snapshot(),before)
            self.assertIn("60골드가 필요".encode("cp949").hex(),"".join(out["frames"]))
    def test_legacy_feature_gate_and_close_without_purchase(self):
        oid=self.seed(196);self.sql("UPDATE characters SET mp=1")
        with self.running(False):
            self.goto_shop();out=self.open()
            self.assertNotIn("상위 매직포션".encode("cp949").hex(),"".join(out["frames"]))
            before=self.snapshot();self.packet(body_request(title(196)));self.use(oid)
            self.assertEqual(self.snapshot(),before)
        with self.running():
            self.goto_shop();self.open();self.packet(body_request("상위 힐링포션"))
            body=self.packet(body_request("닫기"));before=self.snapshot()
            self.assertIn("Exit();".encode().hex(),"".join(body["frames"]))
            self.packet(struct.pack("<I",0x383))
            self.assertEqual(self.snapshot(),before)
    def test_dead_actor_late_potion_request_never_revives_or_consumes(self):
        for definition in (191,193,194,196):
            with self.subTest(definition=definition):
                self.setUp();oid=self.seed(definition)
                self.sql("UPDATE characters SET hp=0,mp=1")
                with self.running():
                    before=self.snapshot();self.use(oid)
                    self.assertEqual((self.state["character"]["hp"],self.state["character"]["mp"],
                        self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,))[0][0]),(0,1,5))
                    self.assertEqual(self.snapshot(),before)
    def test_store_dead_guard_cannot_be_bypassed_by_direct_consumption(self):
        ids=[self.seed(d,slot=n+10) for n,d in enumerate((191,193,194,196))]
        self.sql("UPDATE characters SET hp=0,mp=1")
        revision=self.sql("SELECT revision FROM characters")[0][0];before=self.snapshot()
        requests=[dict(op="potion",owner=1,revision=revision,wire_id=oid) for oid in ids]
        result=subprocess.run([str(ROOT/"arcane/rust/target/debug/arcane-server.exe"),"check-store","--save",str(self.path)],
            input="".join(json.dumps(r)+chr(10) for r in requests),capture_output=True,text=True,encoding="utf-8",
            timeout=15,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.assertEqual(result.returncode,0,result.stderr)
        replies=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(replies,[dict(ready=True)]+[dict(error="character is dead")]*4)
        self.assertEqual(self.snapshot(),before)

    def test_split_merge_and_quick_movement_keep_high_potion_identity(self):
        oid=self.seed(200,slot=2)
        with self.running():
            item=self.item(200);owner=self.state["character"]["object_id"]
            self.packet(pickup(item,owner,count=2));held=self.state["held_item"]
            fresh=dict(item,wire_id=held["wire_id"],quantity=2)
            self.packet(place(fresh,2,20,0,other=oid,operation=0))
            self.assertEqual(sorted((i["quantity"],i["container"]) for i in self.state["character"]["items"] if i["definition_id"]==200),[(2,2),(3,0)])
            before=self.snapshot();self.use(oid+999);self.assertEqual(self.snapshot(),before)
            self.packet(pickup(fresh,owner));self.packet(place(fresh,0,10,2,operation=2))
            self.assertEqual([(i["wire_id"],i["quantity"],i["container"]) for i in self.state["character"]["items"] if i["definition_id"]==200],[(oid,5,0)])
    def test_original_catalog_navigation_cached_back_and_all_purchase_intents(self):
        # Original menu VM/registration/selection; no window or pixel hit test.
        for definition in POTIONS:
            with self.subTest(definition=definition),self.running():
                self.goto_shop();opening=self.open()
                player=self.state["character"]["object_id"];npc=self.npc_id("K07/pharmacist")
                with contextlib.chdir(ROOT),contextlib.redirect_stdout(io.StringIO()):
                    scope=runpy.run_path(str(ROOT/"inspection/astra-native-economy/setevent_probe.py"))
                c=scope["c"];arc=scope["ARC"];buf=scope["BUF"]
                c.put(scope["PLAYER"]+0x48,player);c.put(scope["PLAYER"]+0x3cb0,npc)
                c.put(0x533510,player);c.put(scope["NPC"]+0x48,npc)
                c.call(0x4c2b00,0x58dd1c,[scope["NPC"]])
                raw=bytes.fromhex(opening["frames"][0])
                self.assertEqual(raw[19],0x2a)
                from arcane.arcane_protocol import ArchiveReader
                count=struct.unpack_from("<H",raw,20)[0];reader=ArchiveReader(raw[22:])
                keys=[reader.cstring().decode("cp949") for _ in range(count)]
                def dispatch(out):
                    for hx in out["frames"]:
                        payload=bytes.fromhex(hx)[9:];c.uc.mem_write(buf,payload)
                        c.put(arc+0x14,1);c.put(arc+0x24,buf);c.put(arc+0x28,buf+len(payload))
                        c.call(0x437350,0x58cc88,[arc,0x1203],instruction_limit=500000)
                        self.assertEqual(c.get(arc+0x24),buf+len(payload))
                def select(key,cached=False):
                    scope["order"].clear();scope["seen"].clear();c.call(0x44b720)
                    result=c.call(0x413220,scope["NPC"]+0x3f7c,[keys.index(key),0,0,player,npc])
                    self.assertEqual(result,1 if cached else 0)
                    if cached:
                        self.assertFalse(scope["seen"]);self.assertFalse(scope["order"]);return
                    # Existing fixture captures the body-request sender argument.
                    self.assertEqual(scope["seen"],[key])
                    scope["order"].clear();dispatch(self.packet(body_request(key)))
                dispatch(opening);select(category(definition));select("약국 목록")
                select(category(definition),cached=True);select(title(definition))
                request=intent_request(self.state["native"]["intent"]["token"])
                self.assertEqual(scope["order"],[("wire",request.hex()),("exit383",)])
                self.assertEqual(c.get(scope["PLAYER"]+0x3fa8),0)
                before=self.state["character"]["gold"];self.packet(request)
                self.assertEqual(self.state["character"]["gold"],before-POTIONS[definition][1])

class HigherPotionTcpTests(unittest.TestCase):
    setUpClass=orbs.ReturnOrbTcpTests.__dict__["setUpClass"]
    setUp=orbs.ReturnOrbTcpTests.setUp
    server=orbs.ReturnOrbTcpTests.server
    connected=orbs.ReturnOrbTcpTests.connected
    exchange=orbs.ReturnOrbTcpTests.exchange
    enter=orbs.ReturnOrbTcpTests.enter
    sql=orbs.ReturnOrbTcpTests.sql
    snapshot=orbs.ReturnOrbTcpTests.snapshot
    def test_dead_late_requests_preserve_connection_and_save_across_restart(self):
        from test_cat_soul import cat_action
        self.store.claim_grant(self.character["id"])
        ids=[]
        for n,d in enumerate((191,193,194,196)):
            oid=100000900+d;ids.append(oid)
            self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,1,?,5,?,?)",
                (oid,d,0 if n<2 else 2,10+n))
        self.sql("UPDATE characters SET hp=0,mp=1")
        for restart in range(2):
            with self.server(level=16),self.connected() as sock:
                self.enter(sock);before=self.snapshot()
                for oid in ids:
                    x,y=self.sql("SELECT x,y FROM characters")[0]
                    raw=cat_action(args=((5,oid),));raw=raw[:4]+struct.pack("<HH",x,y)+raw[8:]
                    reply=self.exchange(sock,raw,raw,fragmented=True)
                    self.assertIn("사망 상태에서는 포션".encode("cp949"),b"".join(reply))
                    self.assertEqual(self.snapshot(),before)
        # Normal life restored through a test setup: this is not a resurrection mechanic.
        self.sql("UPDATE characters SET hp=1")
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);oid=ids[0];x,y=self.sql("SELECT x,y FROM characters")[0]
            raw=cat_action(args=((5,oid),));raw=raw[:4]+struct.pack("<HH",x,y)+raw[8:]
            self.exchange(sock,raw,fragmented=True)
            self.assertEqual(self.sql("SELECT hp,mp FROM characters"),[(65,1)])
            self.assertEqual(self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,)),[(4,)])

    def test_fragmented_purchase_use_restart_and_legacy_gate(self):
        from test_cat_soul import cat_action
        self.store.claim_grant(self.character["id"])
        self.sql("UPDATE characters SET x=2683,y=4701,gold=600,mp=1")
        with self.server(level=16),self.connected() as sock:
            self.enter(sock)
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key=?",("K07/pharmacist",))[0][0]
            self.exchange(sock,target_action(2,npc,2683,4701),fragmented=True)
            self.exchange(sock,body_request("상위 매직포션"),fragmented=True)
            body=self.exchange(sock,body_request(title(205)),fragmented=True)
            request=intent_request(token_from_body(b"".join(body)))
            self.exchange(sock,request,request,struct.pack("<I",0x383),fragmented=True)
            self.assertEqual(self.sql("SELECT gold FROM characters"),[(420,)])
            oid=self.sql("SELECT wire_id FROM items WHERE definition_id=205")[0][0]
            raw=cat_action(args=((5,oid),));raw=raw[:4]+struct.pack("<HH",2683,4701)+raw[8:]
            self.exchange(sock,raw,fragmented=True)
            self.assertEqual(self.sql("SELECT mp FROM characters"),[(51,)])
            self.assertEqual(self.sql("SELECT wire_id FROM items WHERE definition_id=205"),[])
        oid=100001205
        self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,1,205,1,2,20)",(oid,))
        self.sql("UPDATE characters SET mp=1")
        raw=cat_action(args=((5,oid),));raw=raw[:4]+struct.pack("<HH",2683,4701)+raw[8:]
        with self.server(level=15),self.connected() as sock:
            self.enter(sock);before=self.snapshot();self.exchange(sock,raw,fragmented=True)
            self.assertEqual(self.snapshot(),before)
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);self.exchange(sock,raw,fragmented=True)
            self.assertEqual(self.sql("SELECT mp FROM characters"),[(51,)])
            self.assertEqual(self.sql("SELECT wire_id FROM items WHERE wire_id=?",(oid,)),[])

if __name__=="__main__":unittest.main()
