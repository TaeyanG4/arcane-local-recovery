"""Version 1.0.0: original orb bytes and atomic disposable-save travel."""
import json,struct,subprocess,unittest,time
from pathlib import Path
import test_fireball as fireball
import test_nutrition as nutrition
import test_city_supply as city
import test_rust_compat as compatibility
from test_rust_world import READY,pickup,place
from test_cat_soul import cat_action
from test_local_world import target_action
from test_native_menu import body_request,intent_request,token_from_body
import test_native_protocol as protocol
from probe_skill_integration import prepared

ROOT=Path(__file__).resolve().parents[1]
ORBS={473:("셀리안귀환구슬","I09",5207,3207),482:("스피노귀환구슬","K07",4134,3693),
      485:("문트귀환구슬","L12",6545,5906),486:("헬로스귀환구슬","M07",4129,6096)}
FLAGS=(*city.FLAGS,"--meditation","--return-orbs","--stack-transfers")

class ReturnOrbNativeTests(unittest.TestCase):
    setUpClass=classmethod(compatibility.RustCompatibilityTests.setUpClass.__func__)
    rust=nutrition.NutritionContractsTests.rust
    compare=compatibility.RustCompatibilityTests.compare

    def test_original_full_live_inventory_and_stack_bounds(self):
        for definition in ORBS:
            for container,slot,quantity in ((0,0,1),(0,41,20),(2,0,2),(2,20,20)):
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
                item["quantity"]=21
                self.compare([(dict(op="player",character=ch,preview=False),None)])

class ReturnOrbWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    npc_id=nutrition.FoodMedicineWorldTests.npc_id
    goto_shop=nutrition.FoodMedicineWorldTests.goto_shop
    use=nutrition.FoodMedicineWorldTests.use

    def setUp(self):
        nutrition.NutritionWorldTests.setUp(self)
        self.sql("UPDATE characters SET gold=1200")
    def running(self,enabled=True):
        return fireball.FireballTests.running(self,FLAGS if enabled else city.FLAGS)
    def item(self,definition):
        return next(i for i in self.state["character"]["items"] if i["definition_id"]==definition)
    def buy(self,definition,key="K07/pharmacist"):
        c=self.state["character"];npc=self.npc_id(key)
        opened=self.packet(target_action(2,npc,c["x"],c["y"]))
        title=ORBS[definition][0]+" (300골드)"
        self.assertIn(title.encode("cp949").hex(),"".join(opened["frames"]))
        body=self.packet(body_request(title))
        request=intent_request(token_from_body(bytes.fromhex("".join(body["frames"]))))
        before=self.state["character"]["gold"]
        out=self.packet(request);self.assertEqual(self.state["character"]["gold"],before-300)
        saved=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),saved)
        self.packet(struct.pack("<I",0x383))
        return out
    def seed_orb(self,definition=473,quantity=2,container=0,slot=10):
        oid=100000900+definition
        self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,1,?,?,?,?)",
                 (oid,definition,quantity,container,slot))
        return oid
    def location(self):
        c=self.state["character"];return c["map"],c["x"],c["y"],c["z"]
    def consume(self,oid,definition,remaining):
        before=self.location()
        self.use(oid);self.assertEqual(self.state["pending_map"],ORBS[definition][1])
        self.assertEqual(self.location(),before)
        self.assertEqual(self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,))[0][0],remaining+1)
        # Loading ignores replayed use, movement and purchase requests.
        self.use(oid)
        out=self.packet(READY)
        self.assertEqual(self.location(),(*ORBS[definition][1:],0))
        self.assertEqual(self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,)),[(remaining,)] if remaining else [])
        saved=self.snapshot();self.packet(READY);self.assertEqual(self.snapshot(),saved)
        c=self.state["character"];kind=0x39 if remaining else 0x22
        self.assertIn(struct.pack("<IBI",c["object_id"],kind,oid).hex(),"".join(out["frames"]))
        return out

    def select(self,key):
        c=self.state["character"];npc=self.npc_id("K07/pharmacist")
        opening=self.packet(target_action(2,npc,c["x"],c["y"]))
        return opening,self.packet(body_request(key))

    def test_original_nine_choice_menu_executes_each_orb_and_exit(self):
        for index,definition in enumerate(ORBS,6):
            nutrition.FoodMedicineWorldTests.native_menu_contract(self,ORBS[definition][0]+" (300골드)",index)

    def test_four_purchases_roundtrip_quick_slot_and_reconnect(self):
        with self.running():
            self.goto_shop()
            for definition in ORBS:self.buy(definition)
            self.assertEqual(self.state["character"]["gold"],0)
            for definition in ORBS:
                item=self.item(definition);owner=self.state["character"]["object_id"]
                self.packet(pickup(item,owner));self.packet(place(item,2,20,1))
                self.assertEqual(self.item(definition)["container"],2)
                self.consume(item["wire_id"],definition,0)
            after=self.state["character"]
        with self.running():
            current=self.state["character"]
            for key in ("map","x","y","z","items","gold"):self.assertEqual(current[key],after[key])

    def test_disconnect_before_ready_preserves_item_and_position_then_retry_commits(self):
        oid=self.seed_orb()
        with self.running():
            prior=self.location();self.use(oid)
            self.assertEqual(self.state["pending_map"],"I09")
        self.assertEqual(self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,)),[(2,)])
        with self.running():
            self.assertEqual(self.location(),prior);self.consume(oid,473,1)
        with self.running():
            self.assertEqual(self.location(),(*ORBS[473][1:],0))
            self.consume(oid,473,0) # Same-map return remains an explicit consumable use.
            saved=self.snapshot();self.use(oid);self.assertEqual(self.snapshot(),saved)

    def test_final_commit_failure_rolls_back_item_visit_and_location_then_ready_retries(self):
        oid=self.seed_orb()
        with self.running():
            prior=self.location();self.use(oid)
            self.sql("CREATE TRIGGER reject_return BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'return'); END")
            before=self.snapshot()
            result=self.request("packet",hex=READY.hex())
            self.assertIn("error",result);self.assertEqual(self.snapshot(),before)
            self.assertEqual(result["state"]["pending_map"],"I09")
            self.sql("DROP TRIGGER reject_return")
            self.packet(READY);self.assertEqual(self.location(),(*ORBS[473][1:],0))
            self.assertEqual(self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,)),[(1,)])

    def test_wrong_owner_moving_and_held_items_never_consume(self):
        oid=self.seed_orb()
        with self.running():
            before=self.snapshot()
            self.use(oid+1);self.assertEqual(self.snapshot(),before)
            raw=cat_action(args=((5,oid),))
            self.packet(raw[:4]+struct.pack("<HH",4209,3696)+raw[8:])
            self.assertIsNone(self.state["pending_map"]);self.assertEqual(self.snapshot(),before)
            item=self.item(473);self.packet(pickup(item,self.state["character"]["object_id"]))
            self.use(oid);self.assertIsNone(self.state["pending_map"]);self.assertEqual(self.snapshot(),before)
        with self.running(enabled=False):
            before=self.snapshot();self.use(oid);self.assertEqual(self.snapshot(),before)
            self.assertIsNone(self.state["pending_map"])

    def test_each_city_pharmacy_and_insufficient_gold(self):
        cities=(("K07","K07/pharmacist",2683,4701),("I09","I09/drugseller",5360,7120),
                ("M07","M07/karim",6887,7031),("L12","L12/jamie",3440,1872))
        with self.running():
            for definition,(mapid,key,x,y) in zip(ORBS,cities):
                if self.location()[0]!=mapid:self.ok("command",text="travel "+mapid);self.packet(READY)
                self.ok("command",text=f"tp {x} {y}");self.packet(READY)
                self.buy(definition,key)
            c=self.state["character"];npc=self.npc_id("L12/jamie")
            self.packet(target_action(2,npc,c["x"],c["y"]))
            body=self.packet(body_request(ORBS[473][0]+" (300골드)"))
            request=intent_request(token_from_body(bytes.fromhex("".join(body["frames"]))))
            before=self.snapshot();out=self.packet(request);self.assertEqual(self.snapshot(),before)
            self.assertIn("300골드가 필요".encode("cp949").hex(),"".join(out["frames"]))


    def test_full_stack_refill_limit_and_purchase_failure_are_atomic(self):
        oid=self.seed_orb(quantity=19)
        with self.running():
            self.goto_shop();self.buy(473);self.assertEqual(self.item(473)["quantity"],20)
            c=self.state["character"];npc=self.npc_id("K07/pharmacist")
            self.packet(target_action(2,npc,c["x"],c["y"]))
            body=self.packet(body_request(ORBS[473][0]+" (300골드)"))
            before=self.snapshot();self.packet(intent_request(token_from_body(bytes.fromhex("".join(body["frames"])))))
            self.assertEqual(self.snapshot(),before);self.packet(struct.pack("<I",0x383))
            self.sql("CREATE TRIGGER reject_purchase BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'purchase'); END")
            c=self.state["character"];self.packet(target_action(2,npc,c["x"],c["y"]))
            body=self.packet(body_request(ORBS[482][0]+" (300골드)"))
            before=self.snapshot()
            result=self.request("packet",hex=intent_request(token_from_body(bytes.fromhex("".join(body["frames"])))).hex())
            self.assertIn("error",result);self.assertEqual(self.snapshot(),before)
            self.sql("DROP TRIGGER reject_purchase")

    def test_pending_stale_revision_and_timeout_cannot_consume(self):
        oid=self.seed_orb()
        with self.running():
            self.use(oid)
            self.sql("UPDATE characters SET revision=revision+1")
            before=self.snapshot();result=self.request("packet",hex=READY.hex())
            self.assertIn("error",result);self.assertEqual(self.snapshot(),before)
        with self.running():
            self.use(oid);before=self.snapshot();self.now+=60.01
            result=self.request("packet",hex=READY.hex())
            self.assertIn("error",result);self.assertEqual(self.snapshot(),before)

import test_mana_recovery as recovery
import test_meditation as meditation
class ReturnOrbTcpTests(unittest.TestCase):
    setUpClass=recovery.RecoveryTcpTests.__dict__["setUpClass"]
    setUp=recovery.RecoveryTcpTests.setUp
    server=recovery.RecoveryTcpTests.server
    connected=recovery.RecoveryTcpTests.connected
    exchange=recovery.RecoveryTcpTests.exchange
    enter=meditation.MeditationTcpTests.enter
    sql=meditation.MeditationTcpTests.sql
    snapshot=recovery.RecoveryTcpTests.snapshot

    def test_real_tcp_loading_eof_fragmented_ready_restart_and_legacy_gate(self):
        self.store.claim_grant(self.character["id"]);oid=100000999
        self.sql("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,1,473,2,2,20)",(oid,))
        raw=cat_action(args=((5,oid),))
        with self.server(level=16):
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,raw,fragmented=True)
                self.assertEqual(self.sql("SELECT map FROM characters"),[("K07",)])
                self.assertEqual(self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,)),[(2,)])
            with self.connected() as sock:
                self.enter(sock);self.exchange(sock,raw,raw,fragmented=True)
                replies=self.exchange(sock,READY,fragmented=True)
                self.assertEqual(self.sql("SELECT map,x,y FROM characters"),[("I09",5207,3207)])
                self.assertEqual(self.sql("SELECT quantity FROM items WHERE wire_id=?",(oid,)),[(1,)])
                marker=struct.pack("<IBII",self.character["object_id"],0x39,oid,1)
                self.assertIn(marker,b"".join(replies))
                before=self.snapshot();self.exchange(sock,READY,fragmented=True);self.assertEqual(self.snapshot(),before)
        with self.server(level=15),self.connected() as sock:
            self.enter(sock);current=raw[:4]+struct.pack("<HH",5207,3207)+raw[8:]
            before=self.snapshot();self.exchange(sock,current);self.assertEqual(self.snapshot(),before)
        with self.server(level=16),self.connected() as sock:
            self.enter(sock);self.exchange(sock,current);self.exchange(sock,READY)
            self.assertEqual(self.sql("SELECT * FROM items WHERE wire_id=?",(oid,)),[])

if __name__=="__main__":unittest.main(verbosity=2)
