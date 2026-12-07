"""Version 1.6.0: Beholder/Confusion native contracts and disposable schema27."""
from contextlib import closing,contextmanager
import hashlib,json,sqlite3,struct,subprocess,sys,unittest
import test_infected_hunting as infected
import test_frontier_hunting as frontier
import test_frontier_native as native
import test_rust_migration as migration
import test_fireball as fireball
import test_enervation as enervation
import test_dungeon_campaign as campaign
import test_dungeon_navigation as navigation
from arcane.skill_rules import EXPERIENCE
from arcane import client_frontier_patch as patch,client_loot_shop_patch as loot
from arcane.client_image import verify_windows_image_bytes
from arcane.world_protocol import event,batch,UNASSIGNED_ID
from test_rust_world import READY
from prepare_runtime import SOURCE,build_client
from shop_coin_probe import render_numbers
from shop_refresh_probe import NPC

FLAGS=(*infected.FLAGS,"--caster-hunt")

class CasterHarness(infected.InfectedHarness):
    def __init__(self,definition=2059):
        super().__init__(definition)
        self.c.uc.mem_write(loot.CODE_VA,patch.section(True,True,True))
        self.c.uc.ctl_remove_cache(loot.CODE_VA,loot.CODE_VA+loot.CODE_SIZE)
    def clear_cursor(self):
        self.feed(batch(self.player,[event(self.player,0x20,struct.pack("<5I",
            UNASSIGNED_ID,UNASSIGNED_ID,d,1,self.player)) for d in (2030,2031,2033,2035,2037,2054,2059,2061)]))

class CasterNativeTests(unittest.TestCase):
    def harness(self):return CasterHarness()
    test_owned_single_item_guards=native.FrontierClientTests.test_owned_single_item_guards
    def test_exact_image_price_native_selection_and_cleanup(self):
        raw,manifest=build_client((SOURCE/"Main.exe").read_bytes(),equipment_sale=True,frontier=True,infected=True,casters=True)
        self.assertTrue(manifest["casters"]);patch.verify_casters_patch(raw);verify_windows_image_bytes(raw)
        with self.assertRaises(ValueError):patch.verify_infected_patch(raw)
        with self.assertRaises(ValueError):build_client((SOURCE/"Main.exe").read_bytes(),casters=True)
        for offset in (loot.CODE_RAW,loot.CODE_RAW+loot.CODE_SIZE-1,loot.SECTION_HEADER,len(raw)-1,patch.CASTER_CODE_RAW,0x488d4,0x959e3):
            bad=bytearray(raw);bad[offset]^=1
            with self.assertRaises(ValueError):patch.verify_casters_patch(bad)
        old=infected.InfectedHarness(2059);old.issue();old.select();old.requests.clear();old.confirm();self.assertEqual(old.requests,[])
        h=self.harness();h.issue();h.select()
        shown=render_numbers(h.c,h.ui,0x42ff3a,0x43008d)
        self.assertEqual([r[3] for r in shown if r[0]=="0x42a110" and r[1] in (0x109,0x108)],[17,17])
        h.requests.clear();h.confirm();h.confirm()
        self.assertEqual(h.requests,[struct.pack("<IB5I",0x222,1,h.loot_id,1,2059,1,h.c.get(NPC+0x48))])
        h.feed(h.sale_control(2,revision=2,gold=767));h.clear_cursor()
        h.feed(batch(h.player,[event(h.player,0x22,struct.pack("<I",h.loot_id))]));h.feed(h.sale_control(3,revision=2,gold=767))
        self.assertEqual(h.phase(),0);self.assertEqual(h.c.get(h.player_bag+8),0)

    def test_native_mental_replacement_intelligence_full_npc_and_leglock(self):
        from test_monster_movement import prepared
        from native_codec import OBJ
        sys.path.insert(0,str(fireball.ROOT/"inspection/dagger-sword-research"))
        from probe_dagger_attack import read_into
        c,player,animal,owner,target=prepared(193)
        intelligence=c.call(0x483280,target);strength=c.call(0x4831a0,target);speed=c.call(0x483400,target)
        def status(a,k):c.dispatch(player["object_id"],[event(animal["object_id"],k,struct.pack("<II",a,player["object_id"]))])
        status(1041,0x1c);status(1042,0x1c)
        self.assertEqual(c.call(0x483120,target),4);self.assertEqual(c.call(0x483280,target),intelligence-10)
        self.assertEqual(c.call(0x4831a0,target),strength);self.assertEqual(c.call(0x483400,target),max(0,speed-3))
        c.actor=target;expected=c.write_actor();animal["active_effects"]=[dict(ability_id=a,state="ACTIVE") for a in (1041,1042)]
        result=subprocess.run([str(campaign.SERVER.with_name("arcane-compat.exe"))],input=json.dumps(dict(op="player",character=animal,preview=False))+"\n",text=True,encoding="utf-8",capture_output=True,timeout=10,check=True)
        raw=bytes.fromhex(json.loads(result.stdout)["ok"]);self.assertEqual(raw,expected)
        fresh=c.call(0x4b6f90,OBJ+0x68000,[6,0]);read_into(c,fresh,raw);c.call(0x47d720,fresh)
        self.assertEqual(c.call(0x483120,fresh),4);self.assertEqual(c.call(0x483280,fresh),intelligence-10)
        status(1042,0x1d);status(1043,0x1c)
        self.assertEqual(c.call(0x483120,target),5);self.assertEqual(c.call(0x483280,target),intelligence)
        self.assertEqual(c.call(0x4831a0,target),strength-10)
        status(1043,0x1d);status(1042,0x1c)
        self.assertEqual(c.call(0x483120,target),4);self.assertEqual(c.call(0x4831a0,target),strength)
        status(1042,0x1d);self.assertEqual(c.call(0x483120,target),0)
        self.assertEqual(c.call(0x483400,target),max(0,speed-3))

from test_client_vitals import VitalsHarness
from test_client_arrow import ArrowHarness
from test_client_projectile import ProjectileHarness
from test_client_archery import BowHarness
from arcane import client_arrow_patch as arrows,client_equipment_sale_patch as equipment,client_shop_patch as shop
from arcane.arcane_protocol import frame

class CasterEffectHarness(VitalsHarness):
    def __init__(self):
        super().__init__(193)
        self.c.load_sfx(((78,"SI_ELECTRONIC_BOLT","electronic_bolt"),(5,"SI_ARROW","arrow"),(6,"SI_BOLT","bolt"),
            (44,"SI_FIREBALL","fireball"),(45,"SI_FIREBALL_SUB","fireballSub"),(37,"SI_EXPLOSION3","explosion3")))
        from unicorn import UC_HOOK_CODE
        from unicorn.x86_const import UC_X86_REG_EIP
        # Native effect creation precedes this local-target text formatting.
        # Isolate CString/UI only, as in the original response probe.
        self.c.uc.hook_add(UC_HOOK_CODE,lambda u,*_:u.reg_write(UC_X86_REG_EIP,0x448a3e),
            begin=0x44898c,end=0x44898c)
        raw,_=build_client((SOURCE/"Main.exe").read_bytes(),equipment_sale=True,frontier=True,infected=True,casters=True)
        c=self.c;c.uc.mem_map(equipment.CODE_VA,equipment.CODE_SIZE)
        c.uc.mem_write(equipment.CODE_VA,raw[equipment.CODE_RAW:])
        c.uc.mem_write(loot.CODE_VA,raw[loot.CODE_RAW:loot.CODE_RAW+loot.CODE_SIZE])
        c.extra_code_range=(shop.CODE_VA,equipment.CODE_VA+equipment.CODE_SIZE)
        for site,old,_ in [*equipment.sites(),*patch.caster_hooks()]:
            c.uc.mem_write(site,raw[site-0x400000:site-0x400000+len(old)])
            c.uc.ctl_remove_cache(site,site+len(old))
        self.feed(self.snapshot())
    def wire(self,op,token,*,source=None,target=None,session=7,owner=None):
        return frame(b"#",struct.pack("<4sHBB7I",b"PFX4",4,op,0,session,
            self.player["object_id"] if owner is None else owner,token,
            self.animal["object_id"] if source is None else source,
            self.player["object_id"] if target is None else target,1052,0))
    def spawn(self,token=None):
        if token is not None:self.feed(self.wire(1,token))
        body=struct.pack("<III6h5I",93,self.player["object_id"],self.animal["object_id"],4208,3696,0,4496,3696,0,0,1052,0,0,0)
        self.c.dispatch(self.player["object_id"],[event(self.animal["object_id"],0x18,body)])
        return self.effects[-1]
    def slots(self):
        return [struct.unpack("<4I",self.c.uc.mem_read(patch.CASTER_STATE_VA+arrows.SLOTS+i*16,16)) for i in range(arrows.SLOT_COUNT)]
    removed=ArrowHarness.removed
    binding=ArrowHarness.binding

class CasterBridgeTests(unittest.TestCase):
    def test_original_effect_cancel_retire_replay_and_isolated_tables(self):
        h=CasterEffectHarness();a=h.spawn(1);b=h.spawn(2)
        self.assertEqual(h.c.get(a),0x5108f8);self.assertNotEqual(h.c.get(a+0x28),0)
        self.assertIn(h.binding(1,a),h.slots());h.tick(3)
        h.feed(h.wire(2,1));self.assertTrue(h.removed(a));self.assertFalse(h.removed(b))
        h.feed(h.wire(3,2));h.feed(h.wire(2,2));self.assertFalse(h.removed(b))
        h.tick(48);self.assertTrue(h.removed(b));self.assertFalse(any(r[0] for r in h.slots()))
        h.feed(ProjectileHarness.wire(h,1,1));f=ProjectileHarness.spawn(h)
        h.feed(ArrowHarness.wire(h,1,1));a=ArrowHarness.spawn(h)
        h.feed(BowHarness.wire(h,1,1));b=BowHarness.spawn(h)
        c=h.spawn(3);h.feed(h.wire(2,3));self.assertTrue(h.removed(c))
        for pointer in (f,a,b):self.assertFalse(h.removed(pointer))
        for method in (ProjectileHarness.wire,ArrowHarness.wire,BowHarness.wire):h.feed(method(h,2,1))
        for pointer in (f,a,b):self.assertTrue(h.removed(pointer))
        self.assertEqual(h.closed,0)

    def test_foreign_scope_stale_pointer_and_native_destruction_guards(self):
        for kwargs in (dict(session=6),dict(owner=1000008),dict(source=50000002),dict(target=1000008)):
            h=CasterEffectHarness();p=h.spawn(1);h.feed(h.wire(2,1,**kwargs));self.assertFalse(h.removed(p));self.assertEqual(h.closed,0)
        for mutation in ("unlisted","field","type","source","target","unmapped"):
            h=CasterEffectHarness();p=h.spawn(1);c=h.c
            if mutation=="unlisted":c.put(c.get(0x58CCE4)+0x218,0)
            elif mutation=="unmapped":c.put(patch.CASTER_STATE_VA+arrows.SLOTS+12,0x70000000)
            else:
                offset,value={"field":(0x34,0),"type":(0,0x510658),"source":(0x90,50000002),"target":(0x94,1000008)}[mutation]
                c.put(p+offset,value)
            h.feed(h.wire(2,1));self.assertFalse(h.removed(p));self.assertFalse(any(r[0] for r in h.slots()))
        h=CasterEffectHarness();p=h.spawn(1);h.c.reading=False;h.c.call(0x4959e0,p,[1])
        self.assertFalse(any(r[0] for r in h.slots()));h.c.put(p+0x30,0,1)
        h.feed(h.wire(2,1));self.assertFalse(h.removed(p))

    def test_fragmentation_wrong_effect_pending_cancel_and_fail_closed(self):
        h=CasterEffectHarness()
        for b in h.wire(1,1):h.feed(bytes([b]))
        ProjectileHarness.spawn(h);p=h.spawn();self.assertIn(h.binding(1,p),h.slots())
        h.feed(h.wire(1,2));h.feed(h.wire(2,2));q=h.spawn()
        self.assertFalse(any(r[3]==q for r in h.slots()))
        h.feed(h.wire(1,1));self.assertFalse(any(r[3]==q for r in h.slots()))
        for offset,value in ((4,b"\x01"),(6,b"\x00"),(7,b"\x01"),(16,bytes(4)),(28,bytes(4)),(32,b"\x01")):
            h=CasterEffectHarness();body=bytearray(h.wire(1,1)[5:]);body[offset:offset+len(value)]=value
            h.feed(frame(b"#",body));self.assertEqual(h.closed,1,(offset,value))
        h=CasterEffectHarness();h.feed(h.wire(1,1)+h.wire(1,2));self.assertEqual(h.closed,1)

class CasterMigrationTests(unittest.TestCase):
    setUpClass=infected.InfectionMigrationTests.__dict__["setUpClass"]
    setUp=infected.InfectionMigrationTests.setUp
    seed=infected.InfectionMigrationTests.seed
    filled=infected.InfectionMigrationTests.filled
    store=infected.InfectionMigrationTests.store
    run_command=infected.InfectionMigrationTests.run_command
    check_backup=infected.InfectionMigrationTests.check_backup
    def test_versions_children_backup_and_no_downgrade(self):
        for version,command in ((0,None),(1,None),(7,None),(18,"tactics"),(24,"frontier"),(26,"infected")):
            self.path=self.root/str(version)/"save.sqlite3"
            if version:
                self.seed(min(version,7))
                if command:self.run_command("migrate-"+command+"-store")
            before=migration.snapshot(self.path,schema=True) if version else None
            report=self.run_command("migrate-caster-store")
            self.assertEqual((report["from_version"],report["to_version"]),(version,27))
            if before:self.check_backup(report["backup"],before)
            after=migration.snapshot(self.path,schema=True)
            if version>=24:
                for key in before:
                    if key not in ("schema","user_version"):self.assertEqual(before[key],after[key],key)
            for command in ("migrate-caster-store","migrate-infected-store","migrate-debuff-store","migrate-store"):
                self.assertIsNone(self.run_command(command)["backup"])
            self.assertEqual(migration.snapshot(self.path,schema=True),after)
        self.path=self.root/"filled"/"save.sqlite3";self.filled();self.run_command("migrate-infected-store")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO target_effects SELECT owner_id,spawn_key,1043,wire_id,generation,1,1000000,1012000,1000000 FROM encounters LIMIT 1");db.commit()
        before=migration.snapshot(self.path,schema=True);report=self.run_command("migrate-caster-store");self.check_backup(report["backup"],before)
        after=migration.snapshot(self.path,schema=True)
        for key in before:
            if key not in ("schema","user_version"):self.assertEqual(before[key],after[key],key)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
            db.execute("UPDATE corpses SET definition_id=193");db.execute("UPDATE kill_claims SET drop_definition=2059")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO target_effects SELECT owner_id,spawn_key,1042,target_wire_id,target_generation,generation,cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms FROM target_effects")
            db.rollback()

    def test_custom_ddl_failed_rebuild_and_missing_mental_index_refused_atomically(self):
        for index,sql in enumerate(("CREATE TABLE old_caster_effects(blocked INTEGER)",
            "CREATE INDEX custom ON target_effects(owner_id)","ALTER TABLE target_effects ADD COLUMN extra INTEGER",
            "CREATE TRIGGER custom AFTER DELETE ON medicine_loot BEGIN SELECT 1; END","PRAGMA user_version=27")):
            self.path=self.root/str(index)/"save.sqlite3";self.filled();self.run_command("migrate-infected-store")
            with closing(sqlite3.connect(self.path)) as db:db.execute(sql);db.commit()
            before=migration.snapshot(self.path,schema=True);raw=hashlib.sha256(self.path.read_bytes()).hexdigest()
            self.run_command("migrate-caster-store",success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before);self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),raw)
        self.path=self.root/"missing"/"save.sqlite3";self.run_command("migrate-caster-store")
        with closing(sqlite3.connect(self.path)) as db:db.execute("DROP INDEX one_mental_effect");db.commit()
        before=migration.snapshot(self.path,schema=True);self.run_command("check-store",success=False);self.assertEqual(migration.snapshot(self.path,schema=True),before)

class CasterWorldTests(unittest.TestCase):
    setUpClass=infected.InfectedWorldTests.__dict__["setUpClass"]
    store=infected.InfectedWorldTests.store
    sql=infected.InfectedWorldTests.sql
    snapshot=infected.InfectedWorldTests.snapshot
    ok=infected.InfectedWorldTests.ok
    packet=infected.InfectedWorldTests.packet
    tick=infected.InfectedWorldTests.tick
    def choose(self,kind,map_name='K08',hp=None):
        infected.InfectedWorldTests.choose(self,kind,map_name,hp)
        self.sql('UPDATE characters SET x=x-48')
    pose=infected.InfectedWorldTests.pose
    brain=infected.InfectedWorldTests.brain
    target_state=infected.InfectedWorldTests.target_state
    corpse=infected.InfectedWorldTests.corpse
    take=infected.InfectedWorldTests.take
    offer=infected.InfectedWorldTests.offer
    request_sale=infected.InfectedWorldTests.request_sale
    to_james=infected.InfectedWorldTests.to_james
    ack=infected.InfectedWorldTests.ack
    def setUp(self):
        infected.InfectedWorldTests.setUp(self);self.old_rows=list(self.rows)
        result=subprocess.run([str(campaign.SERVER),"migrate-caster-store","--save",str(self.path)],capture_output=True,text=True,encoding="utf-8",timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.rows=[]
        for name in frontier.MAPS:self.rows+=self.store(dict(op="ensure_encounters",owner=1,map=name))[0]["ok"]
        self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3",(EXPERIENCE[16],))
    @contextmanager
    def running(self,flags=FLAGS):
        with fireball.FireballTests.running(self,flags):yield
    def cast(self,ability=1042):
        c=self.state["character"];return self.packet(enervation.action(self.target["wire_id"],c["x"],c["y"],ability))
    def effects(self):return self.sql("SELECT ability_id FROM target_effects ORDER BY ability_id")
    def controls(self,out):
        return [struct.unpack("<4sHBB7I",bytes.fromhex(raw)[5:]) for raw in out["frames"] if bytes.fromhex(raw)[5:9]==b"PFX4"]
    def shot(self):
        for _ in range(80):
            out=self.tick(.066)
            if self.state.get("monster_spells"):return out
        self.fail("caster did not launch")
    def impact(self):
        for _ in range(95):
            out=self.tick(.066)
            if not self.state["monster_spells"]:return out
        self.fail("spell did not resolve")

    def test_additive_population_old_runtime_and_partial_refusal(self):
        self.assertEqual(len(self.rows),14);self.assertEqual([r for r in self.rows if r["definition_id"]!=193],self.old_rows)
        self.choose(193)
        with self.running(infected.FLAGS):
            self.assertEqual(len(self.state["targets"]),6);self.assertTrue(all(r["definition_id"]!=193 for r in self.state["targets"]))
            mp=self.state["character"]["mp"];self.cast();self.tick(1);self.assertEqual(self.effects(),[]);self.assertEqual(self.state["character"]["mp"],mp)
        self.sql("DELETE FROM encounters WHERE spawn_key='K08/slime/01'")
        before=self.snapshot();self.assertIn("error",self.store(dict(op="ensure_encounters",owner=1,map="K08"))[0]);self.assertEqual(self.snapshot(),before)

    def test_real_spell_effect_delayed_damage_and_mental_damage_category(self):
        for ability,damage in ((None,18),(1042,13),(1043,18)):
            self.choose(193);self.sql("DELETE FROM target_effects");self.sql("UPDATE characters SET hp=60,mp=40")
            with self.running():
                hp=self.state["character"]["hp"];mp=self.state["character"]["mp"]
                if ability:
                    self.cast(ability);self.tick(.661);self.assertEqual(self.effects(),[(ability,)])
                    self.assertEqual(self.state["character"]["mp"],mp-(24 if ability==1042 else 28))
                out=self.shot();self.assertEqual(self.state["character"]["hp"],hp)
                control=self.controls(out);self.assertEqual(len(control),1);self.assertEqual(control[0][2],1)
                self.assertEqual(control[0][7:10],(self.target["wire_id"],self.character["object_id"],1052))
                self.assertIn(struct.pack("<III",93,self.state["character"]["object_id"],self.target["wire_id"]).hex(),"".join(out["frames"]))
                end=self.impact();self.assertEqual(hp-self.state["character"]["hp"],damage)
                self.assertEqual([r[2] for r in self.controls(end)],[3])
                before=self.snapshot();self.tick(0);self.assertEqual(self.snapshot(),before)

    def test_mental_replacement_order_duplicate_and_reconnect(self):
        self.choose(193);self.sql("UPDATE characters SET hp=60,mp=40")
        with self.running():
            self.cast();self.tick(.661);self.assertEqual(self.effects(),[(1042,)])
            mp=self.state["character"]["mp"];self.tick(.4);self.cast();self.assertEqual(self.state["character"]["mp"],mp)
            self.ok("heal");self.cast(1043);out=self.tick(.661)
            self.assertEqual(self.effects(),[(1043,)])
            wire="".join(out["frames"]);old=struct.pack("<IBII",self.target["wire_id"],0x1d,1042,self.character["object_id"]).hex();new=struct.pack("<IBII",self.target["wire_id"],0x1c,1043,self.character["object_id"]).hex()
            self.assertLess(wire.index(old),wire.index(new))
            self.pose(self.target["x"]-700,self.target["y"])
            mp=self.state["character"]["mp"]
        with self.running():
            self.assertEqual(self.effects(),[(1043,)]);self.assertEqual(self.state["character"]["mp"],mp)
            self.assertEqual(self.state["monster_spells"],0)
            self.tick(12.01);self.assertEqual(self.effects(),[])

    def test_flight_lost_map_disconnect_and_failed_impact_are_not_replayed(self):
        self.choose(193);self.sql("UPDATE characters SET hp=60")
        with self.running():
            self.shot();hp=self.state["character"]["hp"]
            left=self.ok("travel",destination="K07",direction=0,kind="entry",local=False)
            self.assertEqual([r[2] for r in self.controls(left)],[2]);self.packet(READY)
            self.assertEqual(self.state["monster_spells"],0);self.tick(2);self.assertEqual(self.state["character"]["hp"],hp)
        self.choose(193)
        with self.running():
            self.shot();hp=self.state["character"]["hp"]
        with self.running():
            self.assertEqual(self.state["monster_spells"],0);self.assertEqual(self.state["character"]["hp"],hp)
            self.shot();self.sql("CREATE TRIGGER fail_hit BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'impact'); END")
            before=self.snapshot();failed=False
            for _ in range(95):
                self.now+=.066;r=self.request("tick")
                if "error" in r:failed=True;break
            self.assertTrue(failed);self.assertEqual(self.snapshot(),before);self.sql("DROP TRIGGER fail_hit")
            self.ok("state");self.assertEqual(self.state["monster_spells"],0);self.tick(0);self.assertEqual(self.state["character"]["hp"],hp)

    def test_homing_follows_player_and_source_death_cancels(self):
        self.choose(193,hp=1);self.sql("UPDATE characters SET hp=60")
        with self.running():
            self.shot();hp=self.state["character"]["hp"]
            self.pose(self.target["x"]-144,self.target["y"]+96)
            self.impact();self.assertEqual(hp-self.state["character"]["hp"],18)
            self.pose(self.target["x"]-48,self.target["y"])
            self.shot();hp=self.state["character"]["hp"]
            self.ok("attack",target=self.target["wire_id"]);self.tick(.066)
            self.assertEqual(self.state["monster_spells"],0);self.assertEqual(self.state["character"]["hp"],hp)
            self.assertEqual(self.state["character"]["experience"],174)

    def test_spell_collapse_cancels_pending_flights_and_ailments(self):
        self.choose(193);self.sql("UPDATE characters SET hp=1")
        with self.running():
            self.shot();self.impact()
            self.assertEqual(self.state["character"]["map"],"K07");self.assertEqual(self.state["monster_spells"],0)
            self.packet(READY);hp=self.state["character"]["hp"];self.tick(.5)
            self.assertEqual(self.state["character"]["hp"],hp)

    def test_loot_native_sale_reconnect_and_replay(self):
        self.choose(193,hp=1)
        with self.running():
            xp=self.state["character"]["experience"];self.ok("attack",target=self.target["wire_id"])
            self.assertEqual(self.state["character"]["experience"],xp+174)
            item=self.take(2059);self.to_james();q,reply=self.offer();gold=self.state["character"]["gold"]
            h=CasterHarness();h.c.put(h.loot+0x48,item);h.c.call(0x4c2b00,0x58dd1c,[h.loot])
            h.identity(self.state["character"]["object_id"],self.npc["wire_id"]);h.wallet(gold,q["revision"]);h.open_sale()
            for raw in reply["frames"]:h.feed(bytes.fromhex(raw))
            h.select();h.confirm();request=h.requests[-1];self.assertEqual(request,self.request_sale(q,2059))
            self.packet(request);self.assertEqual(self.state["character"]["gold"],gold+17)
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
        with self.running():self.assertEqual(self.state["character"]["gold"],gold+17)
        self.assertEqual(self.sql("SELECT unit_price,gold_delta FROM trade_receipts WHERE definition_id=2059"),[(17,17)])

class CasterTacticStoreTests(unittest.TestCase):
    setUpClass=enervation.EnervationStoreTests.__dict__["setUpClass"]
    sql=enervation.EnervationStoreTests.sql
    run_command=enervation.EnervationStoreTests.run_command
    run_store=enervation.EnervationStoreTests.run_store
    cast=enervation.EnervationStoreTests.cast
    def setUp(self):
        enervation.EnervationStoreTests.setUp(self);self.run_command("migrate-caster-store")
        self.sql("UPDATE characters SET mp=40")
    def test_confusion_owner_level_mana_clock_and_duplicate_are_atomic(self):
        for change in (dict(owner=2),dict(generation=2),dict(revision=-1),dict(epoch_ms=-1),dict(epoch_ms=2**63-1)):
            before=migration.snapshot(self.path,schema=True);self.assertIn("error",self.cast(ability=1042,**change));self.assertEqual(migration.snapshot(self.path,schema=True),before)
        for level,mp in ((10,40),(11,23)):
            self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3",(EXPERIENCE[level],));self.sql("UPDATE characters SET mp=?",(mp,))
            before=migration.snapshot(self.path,schema=True);self.assertIn("error",self.cast(ability=1042));self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3",(EXPERIENCE[11],));self.sql("UPDATE characters SET mp=40")
        self.assertIn("ok",self.cast(ability=1042));self.sql("UPDATE characters SET mp=40")
        before=migration.snapshot(self.path,schema=True);self.assertEqual(self.cast(ability=1042),{"error":"Confusion already active"});self.assertEqual(migration.snapshot(self.path,schema=True),before)

    def test_failed_mental_replacement_preserves_old_effect_cost_and_growth(self):
        self.assertIn("ok",self.cast());self.sql("UPDATE characters SET mp=40")
        self.sql("CREATE TRIGGER fail_confusion BEFORE INSERT ON target_effects WHEN NEW.ability_id=1042 BEGIN SELECT RAISE(ABORT,'confusion'); END")
        before=migration.snapshot(self.path,schema=True);self.assertIn("error",self.cast(ability=1042,epoch_ms=1001000));self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.sql("DROP TRIGGER fail_confusion");self.assertIn("ok",self.cast(ability=1042,epoch_ms=1001000))
        self.assertEqual(self.sql("SELECT ability_id FROM target_effects"),[(1042,)])
        self.assertEqual(self.sql("SELECT mp FROM characters WHERE id=1"),[(16,)])

class CasterNavigationTests(unittest.TestCase):
    setUpClass=navigation.FrontierNavigationTests.__dict__["setUpClass"]
    session=navigation.FrontierNavigationTests.session
    run_fields=navigation.FrontierNavigationTests.run_fields
    arguments=navigation.FrontierNavigationTests.arguments
    connected_route=navigation.FrontierNavigationTests.connected_route
    ANCHORS={"K08":[(4144,2992),(5552,3376)],"L11":[(4080,3856),(5520,4176)]}
    test_routes_against_original_collision=navigation.FrontierNavigationTests.test_hunting_routes_against_native_collision

class CasterTcpTests(unittest.TestCase):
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
    def test_caster_loot_sale_lost_reply_restart_old_runtime(self):
        self.roundtrip(193,2059,174,17,"K08","K08/beholder/01",(5552,3376),level=15,previous=14,version=27,population=7)


    def test_real_tcp_caster_launch_damage_and_next_flight_cancel_on_travel(self):
        import time
        import test_rust_server as tcp
        self.store.claim_grant(self.character["id"])
        self.sql("UPDATE characters SET map='K08',x=5408,y=3376")
        with self.server(level=15),self.connected() as sock:
            self.enter(sock)
            source=self.sql("SELECT wire_id FROM encounters WHERE spawn_key='K08/beholder/01'")[0][0]
            hp=self.sql("SELECT hp FROM characters")[0][0]
            wire=[];records=[]
            def receive_until(op,token=None):
                deadline=time.monotonic()+6
                while time.monotonic()<deadline:
                    incoming=self.exchange(sock);wire.extend(incoming)
                    records.extend(struct.unpack("<4sHBB7I",raw[5:]) for raw in incoming if raw[5:9]==b"PFX4")
                    matches=[row for row in records if row[2]==op and (token is None or row[6]==token)]
                    if matches:return matches[-1]
                    time.sleep(.025)
                self.fail("missing PFX4 operation "+str(op))
            retired=receive_until(3);token=retired[6]
            arm=next(row for row in records if row[2]==1 and row[6]==token)
            self.assertEqual(arm[5],self.character["object_id"])
            self.assertEqual(arm[7:10],(source,self.character["object_id"],1052))
            self.assertEqual(hp-self.sql("SELECT hp FROM characters")[0][0],18)
            self.assertIn(struct.pack("<III",93,self.character["object_id"],source),b"".join(wire))
            records.clear();next_arm=receive_until(1)
            self.assertGreater(next_arm[6],token)
            before=self.sql("SELECT hp FROM characters")[0][0]
            left=self.exchange(sock,tcp.chat("home"),READY,fragmented=True)
            stopped=[struct.unpack("<4sHBB7I",raw[5:]) for raw in left if raw[5:9]==b"PFX4"]
            self.assertEqual([(row[2],row[6]) for row in stopped],[(2,next_arm[6])])
            self.assertEqual(self.sql("SELECT map,hp FROM characters"),[("K07",before)])
            time.sleep(.4);self.exchange(sock)
            self.assertEqual(self.sql("SELECT hp FROM characters"),[(before,)])


class CasterProgressionTests(unittest.TestCase):
    setUpClass=infected.InfectedWorldTests.__dict__["setUpClass"]
    sql=infected.InfectedWorldTests.sql
    store=infected.InfectedWorldTests.store
    ok=infected.InfectedWorldTests.ok
    packet=infected.InfectedWorldTests.packet
    tick=infected.InfectedWorldTests.tick
    pose=infected.InfectedWorldTests.pose
    to_james=infected.InfectedWorldTests.to_james
    offer=infected.InfectedWorldTests.offer
    request_sale=infected.InfectedWorldTests.request_sale
    ack=infected.InfectedWorldTests.ack
    running=CasterWorldTests.running
    use=infected.InfectedProgressionTests.use
    rest=infected.InfectedProgressionTests.rest
    def setUp(self):
        infected.InfectedWorldTests.setUp(self)
        result=subprocess.run([str(campaign.SERVER),"migrate-caster-store","--save",str(self.path)],
            capture_output=True,text=True,encoding="utf-8",timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
    def hunt(self,key):
        infected.regional.RegionalProgressionTests.hunt(self,key,2059 if "/beholder/" in key else None)
    def test_earned_short_sword_paid_supplies_full_hp_casters_sale_and_reload(self):
        # Normal HP/cost/rewards; only position/time and early quest selection are simulated.
        infected.regional.RegionalProgressionTests.exercise_progression(self,58)
        import test_magic_potion as potions
        with self.running():
            before_xp=self.state["character"]["experience"]
            for name,entry in (("K08",(4144,2992)),("L11",(4080,3856))):
                self.ok("command",text="home");self.packet(READY);self.npc=self.npcs["K07/pharmacist"]
                self.ok("command",text=f"tp {self.npc['x']} {self.npc['y']}");self.packet(READY)
                quantity=5-sum(i["quantity"] for i in self.state["character"]["items"] if i["definition_id"]==191)
                if quantity:
                    q,_=potions.MagicPotionShopTests.offer(self)
                    potions.MagicPotionShopTests.purchase(self,q,definition=191,quantity=quantity);self.ack()
                self.ok("command",text="travel "+name.lower());self.packet(READY);self.rest(*entry)
                key=name+"/beholder/01";target=next(t for t in self.state["targets"] if t["spawn_key"]==key)
                self.assertEqual((target["hp"],target["max_hp"]),(220,220))
                self.hunt(key);self.npc=self.npcs["K07/general_store"];self.to_james()
                gold=self.state["character"]["gold"];q,_=self.offer()
                self.packet(self.request_sale(q,2059));self.ack()
                self.assertEqual(self.state["character"]["gold"],gold+17)
            self.assertEqual(self.state["character"]["experience"],before_xp+348)
            self.assertEqual(self.sql("SELECT gold FROM characters"),[(750+self.sql("SELECT sum(gold_delta) FROM trade_receipts")[0][0],)])
            saved=(self.state["character"]["gold"],self.state["character"]["knowledge_xp"],self.state["character"]["base_points"])
            print("Caster progression: normal quest/sword5/short sword, full HP Beholders, paid supplies, two sales; gold="+str(saved[0]))
        with self.running():
            self.assertEqual((self.state["character"]["gold"],self.state["character"]["knowledge_xp"],self.state["character"]["base_points"]),saved)

if __name__=="__main__":unittest.main()
