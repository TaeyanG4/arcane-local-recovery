"""Version 1.0.0: original ailment/cure contracts and disposable schema25."""
import hashlib
import json
import sqlite3
import struct
import subprocess
import unittest
from contextlib import closing
from pathlib import Path

import test_rust_migration as migration
import test_rust_compat as compatibility
import test_nutrition as nutrition
import test_medicine as medicine
import test_fireball as fireball
import test_city_supply as city
import test_dungeon_campaign as campaign
import test_native_protocol as protocol
from test_cat_soul import cat_action
from test_rust_world import READY, pickup, place
from test_native_menu import body_request,intent_request,token_from_body
from test_local_world import target_action,move_action
from probe_skill_integration import prepared,SkillCodec
from arcane.skill_rules import EXPERIENCE

ROOT=Path(__file__).resolve().parents[1]
KEYS={174:"식중독약 구입 (50골드)",175:"장티푸스약 구입 (60골드)",192:"저가해독포션 구입 (35골드)"}


class AilmentNativeTests(unittest.TestCase):
    setUpClass=classmethod(compatibility.RustCompatibilityTests.setUpClass.__func__)
    rust=nutrition.NutritionContractsTests.rust
    compare=compatibility.RustCompatibilityTests.compare

    def test_full_live_items_and_two_independent_native_categories(self):
        for definition in (175,192):
            for container,slot,quantity in ((0,0,1),(0,41,5),(2,0,2),(2,20,5)):
                ch=protocol.NativeProtocolTests().character()
                item=dict(wire_id=100000000+definition,definition_id=definition,quantity=quantity,container=container,slot=slot,color=0)
                ch["items"]=[item];ch["nutrition"]=dict(pp=17,food_poisoned=False,typhoid=True,poisoned=True)
                ch["active_effects"]=[dict(ability_id=a,state="ACTIVE") for a in (1020,1021,1044,1046,1200,1270,1271,1272,1273)]
                raw=bytes.fromhex(self.rust([dict(op="player",character=ch,preview=False)])[0])
                c,_=prepared(ch,raw)
                self.assertEqual(c.write_actor(),raw)
                self.assertEqual((c.call(0x483140,c.actor),c.call(0x483130,c.actor),c.call(0x483110,c.actor)),(3,1,65))
                self.assertEqual(c.get(c.get(c.actor+0x49d0)+0x18),11)
                if container==0 and slot==0:
                    empty=dict(ch,items=[])
                    initial=bytes.fromhex(self.rust([dict(op="player",character=empty,preview=False)])[0])
                    c,_=prepared(empty,initial)
                    event=bytes.fromhex(self.rust([dict(op="live_item_add",player=ch["object_id"],item=item)])[0])
                    c.dispatch(ch["object_id"],[event]);self.assertEqual(c.write_actor(),raw)
        ch["nutrition"]["food_poisoned"]=True
        self.compare([(dict(op="player",character=ch,preview=False),None)])


class AilmentMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    run_command=migration.RustMigrationTests.run_command
    check_backup=migration.RustMigrationTests.check_backup

    def test_upgrade_rows_backup_reopen_and_old_selector_preservation(self):
        for version,command in ((0,None),(1,None),(7,None),(11,"medicine"),(12,"nutrition"),(23,"mobility"),(24,"frontier")):
            with self.subTest(version=version):
                self.path=self.root/str(version)/"save.sqlite3"
                if version:
                    self.seed(min(version,7))
                    if command:self.run_command("migrate-"+command+"-store")
                before=migration.snapshot(self.path,schema=True) if version else None
                result=self.run_command("migrate-ailment-store")
                self.assertEqual((result["from_version"],result["to_version"]),(version,25))
                if before:self.check_backup(result["backup"],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=23:
                    for key in before:
                        if key not in ("schema","user_version"):self.assertEqual(before[key],after[key],key)
                for command in ("migrate-ailment-store","migrate-frontier-store","migrate-medicine-store","migrate-store"):
                    self.assertIsNone(self.run_command(command)["backup"])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_conflicts_custom_schema_and_late_ddl_failure_are_atomic(self):
        for index,sql in enumerate(("CREATE TABLE character_ailments(blocked INTEGER)",
            "CREATE TABLE medicine_cooldowns_v25(blocked INTEGER)",
            "CREATE INDEX extra ON medicine_cooldowns(owner_id)",
            "CREATE TRIGGER extra AFTER INSERT ON medicine_cooldowns BEGIN SELECT 1; END",
            "PRAGMA user_version=25")):
            self.path=self.root/str(index)/"save.sqlite3";self.seed()
            self.run_command("migrate-frontier-store")
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True);digest=hashlib.sha256(self.path.read_bytes()).hexdigest()
            self.run_command("migrate-ailment-store",success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
            self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),digest)


class AilmentStoreTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    seed=medicine.MedicineStoreTests.seed
    run_command=medicine.MedicineStoreTests.run_command
    store=medicine.MedicineStoreTests.store
    sql=medicine.MedicineStoreTests.sql
    saved=medicine.MedicineStoreTests.saved
    snapshot=medicine.MedicineStoreTests.snapshot
    level=medicine.MedicineStoreTests.level
    use=medicine.MedicineStoreTests.use
    merchant=nutrition.FoodMedicineStoreTests.merchant
    buy=nutrition.FoodMedicineStoreTests.buy

    def setUp(self):
        migration.RustMigrationTests.setUp(self);self.seed()
        self.run_command("migrate-ailment-store")
    def afflict(self,definition,now=1000000,**changes):
        r=dict(op="ailment",owner=1,revision=self.saved()["revision"],definition=definition,epoch_ms=now)
        r.update(changes);return self.store(r)[0]
    def cure_item(self,item,now=1000000,**changes):
        r=dict(owner=1,revision=self.saved()["revision"],wire_id=item,epoch_ms=now);r.update(changes)
        return self.store(dict(op="ailment_medicine",use=r))[0]

    def test_single_disease_replacement_poison_independence_and_medical_requirements(self):
        self.assertIn("ok",self.afflict(492));self.assertIn("ok",self.afflict(493));self.assertIn("ok",self.afflict(509))
        c=self.saved();self.assertFalse(c["nutrition"]["food_poisoned"]);self.assertTrue(c["nutrition"]["typhoid"]);self.assertTrue(c["nutrition"]["poisoned"])
        for ability,level,gain,flag in ((1203,31,4,"typhoid"),(1204,41,5,"poisoned")):
            self.level(level-1);before=self.snapshot()
            self.assertIn("error",self.use(ability,c["object_id"]));self.assertEqual(self.snapshot(),before)
            self.level(level)
            for target in (None,1,c["object_id"]+1):
                before=self.snapshot();self.assertIn("error",self.use(ability,target));self.assertEqual(self.snapshot(),before)
            old=self.saved();result=self.use(ability,c["object_id"])["ok"]
            self.assertEqual(result["experience_delta"],gain);self.assertFalse(result["character"]["nutrition"].get(flag,False))
            self.assertEqual((result["character"]["hp"],result["character"]["mp"]),(old["hp"],old["mp"]))
            before=self.snapshot();self.assertIn("error",self.use(ability,c["object_id"],now=1010000));self.assertEqual(self.snapshot(),before)
        self.afflict(493,now=1010000);self.afflict(492,now=1010000)
        n=self.saved()["nutrition"];self.assertTrue(n["food_poisoned"]);self.assertFalse(n.get("typhoid",False))

    def test_each_pharmacy_purchase_receipt_bag_quick_cure_and_no_healthy_consumption(self):
        for definition,affliction,price in ((175,493,60),(192,509,35)):
            for index,key in enumerate(("K07/pharmacist","L12/jamie","M07/karim","I09/drugseller")):
                npc=self.merchant(key);before=self.saved()
                result=self.buy(npc,definition_id=definition,quantity=2,request_key=f"{definition*10+index:032x}")["ok"]
                c=result[0];self.assertEqual(c["gold"],1000-price*2)
                item=next(i for i in c["items"] if i["definition_id"]==definition)
                before=self.snapshot();self.assertIn("error",self.cure_item(item["wire_id"]));self.assertEqual(self.snapshot(),before)
                self.assertTrue(self.buy(npc,definition_id=definition,revision=-1,request_key=f"{definition*10+index:032x}")["ok"][2])
                self.afflict(affliction);self.assertIn("ok",self.cure_item(item["wire_id"]))
                c=self.saved()
                self.assertIn("ok",self.store(dict(op="move",owner=1,revision=c["revision"],wire_id=item["wire_id"],source=[0,item["slot"]],destination=[2,19]))[0])
                self.afflict(affliction);self.assertIn("ok",self.cure_item(item["wire_id"]))
                self.assertEqual(self.sql("SELECT * FROM items WHERE wire_id=?",(item["wire_id"],)),[])

    def test_invalid_targets_clocks_and_final_write_failure_preserve_everything(self):
        self.level(41);self.afflict(493);self.afflict(509)
        for request in (dict(definition=510),dict(definition=493,owner=999),dict(definition=493,revision=-1),dict(definition=493,now=999999)):
            before=self.snapshot();self.assertIn("error",self.afflict(**request));self.assertEqual(self.snapshot(),before)
        npc=self.merchant();c=self.buy(npc,definition_id=192,request_key="f"*32)["ok"][0];item=next(i for i in c["items"] if i["definition_id"]==192)
        self.sql("CREATE TRIGGER fail_status BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'last write'); END")
        for run in (lambda:self.use(1203,c["object_id"]),lambda:self.use(1204,c["object_id"]),lambda:self.cure_item(item["wire_id"]),lambda:self.afflict(492)):
            before=self.snapshot();self.assertIn("error",run());self.assertEqual(self.snapshot(),before)
        self.sql("DROP TRIGGER fail_status")
        before=self.snapshot();self.assertIn("error",self.cure_item(item["wire_id"],now=999999));self.assertEqual(self.snapshot(),before)
        self.assertIn("ok",self.cure_item(item["wire_id"]))


class AilmentWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=nutrition.FoodMedicineWorldTests.setUp
    sql=nutrition.FoodMedicineWorldTests.sql
    snapshot=nutrition.FoodMedicineWorldTests.snapshot
    ok=nutrition.FoodMedicineWorldTests.ok
    packet=nutrition.FoodMedicineWorldTests.packet
    tick=nutrition.FoodMedicineWorldTests.tick
    store=campaign.CampaignWorldTests.store
    npc_id=nutrition.FoodMedicineWorldTests.npc_id
    select=nutrition.FoodMedicineWorldTests.select
    use=nutrition.FoodMedicineWorldTests.use
    goto_shop=nutrition.FoodMedicineWorldTests.goto_shop

    def running(self):return fireball.FireballTests.running(self,(*city.FLAGS,"--ailments"))
    def buy(self,definition):
        _,body=self.select(KEYS[definition]);request=intent_request(token_from_body(bytes.fromhex("".join(body["frames"]))))
        return request,self.packet(request)

    def test_native_pharmacy_token_one_charge_quick_cure_reconnect_and_wire_order(self):
        self.sql("UPDATE characters SET gold=1000")
        with self.running():
            self.goto_shop()
            for definition in (175,192):
                request,out=self.buy(definition)
                before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
                self.packet(struct.pack("<I",0x383))
        self.sql("INSERT INTO character_ailments VALUES(1,1,1,0)")
        with self.running():
            self.assertTrue(self.state["character"]["nutrition"]["typhoid"]);self.assertTrue(self.state["character"]["nutrition"]["poisoned"])
            for definition,flag,ailment in ((175,"typhoid",493),(192,"poisoned",509)):
                c=self.state["character"];item=next(i for i in c["items"] if i["definition_id"]==definition)
                self.packet(pickup(item,c["object_id"]));self.packet(place(item,2,19,1))
                out=self.use(item["wire_id"]);wire="".join(out["frames"])
                self.assertFalse(self.state["character"]["nutrition"].get(flag,False))
                self.assertIn(struct.pack("<IBII",c["object_id"],0x1d,ailment,c["object_id"]).hex(),wire)
                self.assertLess(wire.index(struct.pack("<IB",c["object_id"],0x22).hex()),wire.index(struct.pack("<IB",c["object_id"],0x1d).hex()))
                before=self.snapshot();self.use(item["wire_id"]);self.assertEqual(self.snapshot(),before)
        with self.running():
            n=self.state["character"]["nutrition"];self.assertFalse(n.get("typhoid",False));self.assertFalse(n.get("poisoned",False))

    def test_cure_windup_move_disconnect_and_growth(self):
        with self.running():pass
        self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=11",(EXPERIENCE[41],))
        self.sql("INSERT INTO character_ailments VALUES(1,1,1,0)")
        def cast(ability):
            c=self.state["character"];raw=cat_action(args=((7,ability),(5,c["object_id"])))
            return self.packet(raw[:4]+struct.pack("<HH",c["x"],c["y"])+raw[8:])
        with self.running():
            c=self.state["character"];cast(1203)
            self.assertEqual(self.state.get("medicine_cast"),1203)
            self.packet(move_action(path=((4210,3696),)));self.tick(1.001)
            self.assertTrue(self.state["character"]["nutrition"]["typhoid"])
            self.assertEqual(self.state["character"]["knowledge_xp"][11],c["knowledge_xp"][11])
            cast(1204)
        with self.running():
            self.assertTrue(self.state["character"]["nutrition"]["poisoned"])
            for ability,flag,gain in ((1203,"typhoid",4),(1204,"poisoned",5)):
                before=self.state["character"];cast(ability);cast(ability);self.tick(.999)
                self.assertTrue(self.state["character"]["nutrition"][flag])
                self.tick(.002);c=self.state["character"]
                self.assertFalse(c["nutrition"].get(flag,False))
                self.assertEqual(c["knowledge_xp"][11],before["knowledge_xp"][11]+gain)
                self.assertEqual(c["mp"],before["mp"])
                saved=self.snapshot();cast(ability);self.tick(1.01);self.assertEqual(self.snapshot(),saved)

    native_menu_contract=nutrition.FoodMedicineWorldTests.native_menu_contract

    def test_original_four_choice_menu_executes_both_new_medicine_intents(self):
        for definition,index in ((175,4),(192,5)):
            self.native_menu_contract(KEYS[definition],index)


class AilmentTcpTests(unittest.TestCase):
    setUpClass=nutrition.NutritionTcpTests.__dict__["setUpClass"]
    setUp=nutrition.NutritionTcpTests.setUp
    server=nutrition.NutritionTcpTests.server
    exchange=nutrition.NutritionTcpTests.exchange
    enter=nutrition.NutritionTcpTests.enter
    exercise_medicine_tcp=nutrition.NutritionTcpTests.exercise_medicine_tcp

    def test_typhoid_purchase_unread_reply_fragmented_use_reconnect_restart(self):
        self.exercise_medicine_tcp(175,60,KEYS[175])

    def test_antidote_purchase_unread_reply_fragmented_use_reconnect_restart(self):
        self.exercise_medicine_tcp(192,35,KEYS[192])
