"""Version 1.0.0: native movement buffs, atomic schema23 and speed reset."""
from contextlib import contextmanager
import struct
import sys
import unittest

import test_fireball as fireball
import test_daylight as sight
import test_rust_migration as migration
from arcane.skill_rules import EXPERIENCE
from test_rust_world import READY
from test_rust_server import chat

SPECS=((1021,2,6,20,1,30000,158),(1273,14,31,45,2,120000,202))
action=sight.action

class MobilityTests(unittest.TestCase):
    SPECS=SPECS
    DEFAULT=1021
    setUpClass=classmethod(sight.DaylightTests.setUpClass.__func__)
    for _name in ("sql","snapshot","ok","packet","tick","mp","cast","launch","effects","has","raw",
                  "test_each_cost_growth_native_effect_duplicate_and_deadline",
                  "test_low_resources_target_path_mode_and_legacy_feature_rejected",
                  "test_unpaid_cancel_drag_hit_disconnect_and_late_mp_change",
                  "test_failed_final_writes_roll_back_and_retry_once"):
        locals()[_name]=getattr(sight.DaylightTests,_name)
    del _name

    def setUp(self):
        fireball.FireballTests.setUp(self)
        for knowledge,level in ((2,6),(14,31)):
            self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=?",(EXPERIENCE[level],knowledge))

    @contextmanager
    def running(self,extra=()):
        with fireball.FireballTests.running(self,("--mobility","--sight",*extra)):yield

    def test_native_growth_and_replay_preserve_speed(self):
        sys.path.insert(0,str(sight.ROOT/"inspection/astra-first-skill"))
        from probe_skill_integration import prepared
        for ability,knowledge,level,cost,gain,duration,effect in SPECS:
            self.sql("UPDATE knowledge_progress SET experience=? WHERE knowledge_id=?",(EXPERIENCE[level+1]-gain,knowledge))
            with self.running():
                self.ok("heal");before=self.state["character"];out=self.launch(ability);after=self.state["character"]
                self.assertEqual(after["knowledge_xp"][knowledge],EXPERIENCE[level+1])
                self.assertNotEqual(after["base_points"],before["base_points"])
                c,_=prepared(before,self.raw(before));owner=before["object_id"];base=c.call(0x483400,c.actor)
                marker=struct.pack("<IBII",owner,0x1c,ability,owner)
                wire=next(bytes.fromhex(f) for f in out["frames"] if marker.hex() in f);offset=wire.index(marker);events=[]
                for length in (13,10,8,8):events.append(wire[offset:offset+length]);offset+=length
                c.dispatch(owner,events);self.assertEqual(c.call(0x483400,c.actor),base+2)
                self.assertEqual(c.write_actor(),self.raw(after))
                fresh,_=prepared(after,self.raw(after));self.assertEqual(fresh.call(0x483400,fresh.actor),base+2)
                self.assertEqual(fresh.write_actor(),self.raw(after))
                self.tick(121)

    def test_nine_effects_plus_poison_reload_and_independent_expiry(self):
        with self.running():
            self.launch(1021);self.tick(1);self.ok("heal");self.launch(1273)
        epoch=1000000+round((self.now-100)*1000)
        for ability,duration in ((1020,180000),(1271,120000),(1044,30000),(1046,30000),(1200,60000),(1270,30000),(1272,30000)):
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'ACTIVE',?,?,?)",(ability,epoch,epoch+duration,epoch))
        sys.path.insert(0,str(sight.ROOT/"inspection/astra-first-skill"))
        from probe_skill_integration import prepared
        from arcane.world_protocol import event
        with self.running():
            saved=self.state["character"];self.assertEqual(len(self.effects()),9)
            for poisoned in (False,True):
                saved["nutrition"]["food_poisoned"]=poisoned
                c,_=prepared(saved,self.raw(saved));owner=saved["object_id"]
                self.assertEqual(c.call(0x483400,c.actor),7)
                self.assertEqual(c.call(0x483850,c.actor),1)
                for ability,speed in ((1021,5),(1273,3)):
                    c.dispatch(owner,[event(owner,0x1d,struct.pack("<II",ability,owner))])
                    self.assertEqual(c.call(0x483400,c.actor),speed)
            self.tick(31);self.assertEqual([e[0] for e in self.effects()],[1020,1200,1271,1273])
            self.tick(90);self.assertEqual([e[0] for e in self.effects()],[1020])
            self.tick(60);self.assertEqual(self.effects(),[])

    def test_speed_cheat_reset_travel_expiry_and_reconnect(self):
        sys.path.insert(0,str(sight.ROOT/"inspection/astra-first-skill"))
        from probe_skill_integration import prepared
        from arcane.world_protocol import event
        with self.running():
            self.launch();saved=self.state["character"];c,_=prepared(saved,self.raw(saved));owner=saved["object_id"]
            def apply(out,kind,size):
                marker=struct.pack("<IB",owner,kind)
                for frame in out["frames"]:
                    wire=bytes.fromhex(frame);offset=wire.find(marker)
                    if offset>=0:c.dispatch(owner,[wire[offset:offset+size]])
            self.assertEqual(c.call(0x483400,c.actor),5)
            apply(self.packet(chat("speed 2")),0x1a,10)
            self.assertEqual(self.state["speed_bonus"],3);self.assertEqual(c.call(0x483400,c.actor),8)
            apply(self.tick(31),0x1d,13);self.assertEqual(c.call(0x483400,c.actor),6)
            apply(self.packet(chat("speed reset")),0x1a,10);self.assertEqual(c.call(0x483400,c.actor),3)
            self.ok("heal");self.launch(1273)
            self.packet(chat("speed 3"));self.assertEqual(self.state["speed_bonus"],6)
            self.ok("travel",destination="L12",direction=0,kind="entry",local=False);out=self.packet(READY)
            self.assertEqual([e[0] for e in self.effects()],[1273]);self.assertEqual(self.state["speed_bonus"],6)
            fresh,_=prepared(self.state["character"],self.raw(self.state["character"]))
            self.assertEqual(fresh.call(0x483400,fresh.actor),5)
        with self.running():
            self.assertEqual(self.state["speed_bonus"],0)
            fresh,_=prepared(self.state["character"],self.raw(self.state["character"]))
            self.assertEqual(fresh.call(0x483400,fresh.actor),5)
            epoch=1000000+round((self.now-100)*1000);self.now+=121
            self.assertTrue(self.has(self.ok("tick",epoch_ms=epoch),1273,0x1d));self.assertEqual(self.effects(),[])

class MobilityMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    check_backup=migration.RustMigrationTests.check_backup
    run_command=migration.RustMigrationTests.run_command
    sql=fireball.FireballTests.sql

    def test_legacy_backup_preserves_effects_and_no_downgrade(self):
        for version,command in ((7,None),(21,"migrate-scouting-store"),(22,"migrate-sight-store")):
            self.path=self.root/f"v{version}"/"save.sqlite3";self.seed(7,owners=1)
            if command:self.run_command(command)
            self.sql("INSERT INTO ability_effects VALUES(1,1270,2,'ACTIVE',1000000,1030000,1000000)")
            if version==22:self.sql("INSERT INTO ability_effects VALUES(1,1020,3,'ACTIVE',1000000,1180000,1000000)")
            before=migration.snapshot(self.path,schema=True);report=self.run_command("migrate-mobility-store")
            self.check_backup(report["backup"],before);self.assertEqual((report["from_version"],report["to_version"]),(version,23))
            after=migration.snapshot(self.path,schema=True)
            for key in ("ability_effects","knowledge_progress","base_stat_progress"):self.assertEqual(after[key],before[key])
            self.assertIsNone(self.run_command("migrate-mobility-store")["backup"])
            self.assertEqual(self.run_command("migrate-sight-store")["to_version"],23)
            self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_failed_rebuild_and_invalid_expired_effect_preserve_database(self):
        for index,mutation in enumerate(("CREATE TABLE ability_effects_v20 (blocked INTEGER)","CREATE INDEX custom_mobility ON ability_effects(state)")):
            self.path=self.root/str(index)/"save.sqlite3";self.seed(7,owners=1);self.run_command("migrate-sight-store")
            self.sql(mutation);before=migration.snapshot(self.path,schema=True);self.run_command("migrate-mobility-store",success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
        for ability,duration in ((1021,29999),(1273,120001)):
            self.path=self.root/str(ability)/"save.sqlite3";self.seed(7,owners=1);self.run_command("migrate-mobility-store")
            self.sql("INSERT INTO ability_effects VALUES(1,?,1,'EXPIRED',1000000,?,1000000)",(ability,1000000+duration))
            before=migration.snapshot(self.path,schema=True);self.run_command("check-store",success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)

if __name__=="__main__":unittest.main()
