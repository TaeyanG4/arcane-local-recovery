"""OLD local encounters, native loot, and atomic permanent boss progress.

All databases are temporary; original assets are read-only and no GUI is run.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import unittest

import test_fireball as fireball
import test_monster_ai as monsters
import test_rust_migration as migration
from test_rust_world import READY, pickup, place

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT/'arcane/rust/target/debug/arcane-server.exe'
COMPAT = ROOT/'arcane/rust/target/debug/arcane-compat.exe'
FLAGS = ('--monster-ai', '--projectile-control', '--arrow-control')


class CampaignMigrationTests(unittest.TestCase):
    setUpClass = classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp = migration.RustMigrationTests.setUp
    seed = migration.RustMigrationTests.seed
    check_backup = migration.RustMigrationTests.check_backup
    run_command = migration.RustMigrationTests.run_command

    def test_all_versions_preserve_rows_and_backup_before_upgrade(self):
        for version in range(1,9):
            with self.subTest(version=version):
                self.path=self.root/f'v{version}'/'save.sqlite3'
                self.seed(min(version,7),owners=1)
                if version==8:self.run_command('migrate-dungeon-store')
                before=migration.snapshot(self.path,schema=True)
                result=self.run_command('migrate-campaign-store')
                self.assertEqual((result['from_version'],result['to_version']),(version,9))
                self.check_backup(result['backup'],before)
                after=migration.snapshot(self.path,schema=True)
                if version>=7:
                    for key in before:
                        if key not in ('schema','user_version'):self.assertEqual(before[key],after[key],key)
                self.assertIsNone(self.run_command('migrate-campaign-store')['backup'])
                self.assertEqual(migration.snapshot(self.path,schema=True),after)

    def test_rebuild_failure_and_custom_schema_leave_original_state(self):
        for sql in ('CREATE TABLE kill_claims_v9(blocked INTEGER)',
                    'CREATE INDEX custom_encounter ON encounters(map)',
                    'ALTER TABLE kill_claims ADD COLUMN extra INTEGER'):
            self.path=self.root/str(len(list(self.root.iterdir())))/'save.sqlite3'
            store=self.seed(7,owners=1);store.ensure_encounters(1,'K07')
            with store.connect() as db:
                identity=db.execute('SELECT wire_id FROM encounters LIMIT 1').fetchone()[0]
                db.execute("INSERT INTO kill_claims VALUES(1,'test',1,?,1000,10,135,1,'pending',NULL)",(identity,))
                db.execute("INSERT INTO corpses VALUES(?,1,'test',1,'K07',205,4304,3696,0,110000000,31000)",(identity,))
                db.execute(sql)
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-campaign-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)
            backups=list((self.path.parent/'backups').glob('*.sqlite3'))
            self.assertEqual(len(backups),1);self.check_backup(backups[0],before)

    def test_forged_version_nine_rejected(self):
        store=self.seed(7,owners=1)
        with store.connect() as db:db.execute('PRAGMA user_version=9')
        before=migration.snapshot(self.path,schema=True)
        self.run_command('migrate-campaign-store',success=False)
        self.assertEqual(migration.snapshot(self.path,schema=True),before)
        self.assertFalse((self.path.parent/'backups').exists())

    def test_nonempty_corpses_preserved_and_new_constraints_enforced(self):
        for version in (7,8):
            self.path=self.root/f'corpse{version}'/'save.sqlite3'
            store=self.seed(7,owners=1);store.ensure_encounters(1,'K07')
            with store.connect() as db:
                identity=db.execute('SELECT wire_id FROM encounters LIMIT 1').fetchone()[0]
                db.execute("INSERT INTO kill_claims VALUES(1,'test',1,?,1000,10,135,1,'pending',NULL)",(identity,))
                db.execute("INSERT INTO corpses VALUES(?,1,'test',1,'K07',205,4304,3696,0,110000000,31000)",(identity,))
            if version==8:self.run_command('migrate-dungeon-store')
            before=migration.snapshot(self.path,schema=True)
            result=self.run_command('migrate-campaign-store');self.check_backup(result['backup'],before)
            after=migration.snapshot(self.path,schema=True)
            for key in before:
                if key not in ('schema','user_version'):self.assertEqual(before[key],after[key],key)
            with store.connect() as db:
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
                for sql in ("UPDATE encounters SET state='defeated'",
                            "UPDATE encounters SET state='defeated',hp=0,respawn_due_epoch_ms=1",
                            "UPDATE kill_claims SET drop_definition=193",
                            "UPDATE kill_claims SET drop_quantity=2"):
                    with self.assertRaises(sqlite3.IntegrityError):db.execute(sql)
            self.assertIsNone(self.run_command('migrate-store')['backup'])
            self.assertIsNone(self.run_command('migrate-dungeon-store')['backup'])
            self.assertEqual(migration.snapshot(self.path,schema=True),after)


class CampaignWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=monsters.MonsterWorldTests.pose
    brain=monsters.MonsterWorldTests.brain
    target_state=monsters.MonsterWorldTests.target_state
    pose=monsters.MonsterWorldTests.pose
    brain=monsters.MonsterWorldTests.brain

    def store(self,*requests):
        result=subprocess.run([str(SERVER),'check-store','--save',str(self.path)],
            input=''.join(json.dumps(r)+'\n' for r in requests),text=True,encoding='utf-8',
            capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()[1:]]

    def setUp(self):
        fireball.FireballTests.setUp(self)
        result=subprocess.run([str(SERVER),'migrate-campaign-store','--save',str(self.path)],
            capture_output=True,text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.rows=self.store(dict(op='ensure_encounters',owner=1,map='OLD'))[0]['ok']

    def choose(self,kind,hp=None):
        self.target=next(r for r in self.rows if r['definition_id']==kind)
        self.sql("UPDATE characters SET map='OLD',x=?,y=?,z=0",(self.target['x'],self.target['y']))
        if hp is not None:self.sql('UPDATE encounters SET hp=? WHERE wire_id=?',(hp,self.target['wire_id']))

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self,FLAGS):yield

    def corpse(self):
        return self.sql('SELECT wire_id,loot_wire_id FROM corpses WHERE definition_id=?',(self.target['definition_id'],))[0]

    def take(self,definition,quick=False):
        corpse,wire=self.corpse();item=dict(wire_id=wire,definition_id=definition,quantity=1)
        self.packet(struct.pack('<II',0x32c,corpse))
        self.packet(pickup(item,corpse))
        self.packet(place(item,2 if quick else 0,20 if quick else 0,1))
        return wire

    def test_population_persists_and_partial_configuration_is_refused(self):
        self.assertEqual(len(self.rows),19)
        self.assertEqual(sorted(r['max_hp'] for r in self.rows),[120]*12+[140]*6+[780])
        self.assertEqual(self.store(dict(op='ensure_encounters',owner=1,map='OLD'))[0]['ok'],self.rows)
        self.sql("DELETE FROM encounters WHERE spawn_key='OLD/sword/01'")
        before=self.snapshot()
        self.assertIn('error',self.store(dict(op='ensure_encounters',owner=1,map='OLD'))[0])
        self.assertEqual(self.snapshot(),before)

    def test_boss_death_trophy_and_reconnect_never_respawn_or_repeat_reward(self):
        self.choose(181,1)
        with self.running():
            prior=self.state['character']['experience'];self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.state['character']['experience'],prior+320)
            self.assertEqual(self.sql('SELECT state,respawn_due_epoch_ms FROM encounters WHERE wire_id=?',(self.target['wire_id'],)),[('defeated',None)])
            wire=self.take(2054,quick=True)
            self.assertEqual(self.sql('SELECT definition_id,container,slot FROM items WHERE wire_id=?',(wire,)),[(2054,2,20)])
            self.tick(3600);self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.sql("SELECT count(*) FROM kill_claims WHERE spawn_key='OLD/acheron/01'"),[(1,)])
            self.ok('command',text='home');self.packet(READY)
            self.ok('command',text='travel OLD');self.packet(READY)
        with self.running():
            self.assertEqual(self.state['character']['experience'],prior+320)
            self.assertEqual(self.sql("SELECT state FROM encounters WHERE spawn_key='OLD/acheron/01'"),[('defeated',)])
            self.assertEqual(sum(i['definition_id']==2054 for i in self.state['character']['items']),1)
        self.assertEqual(self.store(dict(op='encounters',owner=1,map='OLD'))[0]['ok'][0]['state'],'defeated')

    def test_bone_sql_failure_retry_and_thirty_second_respawn(self):
        self.choose(161,1)
        with self.running():
            prior=self.state['character']['experience'];self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.state['character']['experience'],prior+28)
            due=self.sql('SELECT respawn_due_epoch_ms FROM encounters WHERE wire_id=?',(self.target['wire_id'],))[0][0]
            self.assertEqual(due,1000000+round((self.now-100)*1000)+30000)
            self.sql('CREATE TRIGGER reject_bone BEFORE INSERT ON items WHEN NEW.definition_id=2031 BEGIN SELECT RAISE(ABORT,"bone"); END')
            before=self.snapshot();self.take(2031);self.assertEqual(self.snapshot(),before)
            self.assertIsNone(self.state['held_item'])
            self.sql('DROP TRIGGER reject_bone');wire=self.take(2031)
            self.assertEqual(self.sql('SELECT definition_id FROM items WHERE wire_id=?',(wire,)),[(2031,)])
            self.tick(8.1)
            self.assertEqual(self.sql('SELECT state FROM encounters WHERE spawn_key=?',(self.target['spawn_key'],)),[('cooldown',)])
            self.tick(22)
            row=self.sql('SELECT wire_id,hp,state,generation FROM encounters WHERE spawn_key=?',(self.target['spawn_key'],))[0]
            self.assertNotEqual(row[0],self.target['wire_id']);self.assertEqual(row[1:],(120,'alive',2))

    def test_kill_failure_rolls_back_boss_reward_corpse_and_allocator(self):
        self.choose(181,1)
        with self.running():
            self.sql('CREATE TRIGGER reject_corpse BEFORE INSERT ON corpses BEGIN SELECT RAISE(ABORT,"corpse"); END')
            before=self.snapshot();self.assertIn('error',self.request('attack',target=self.target['wire_id']))
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER reject_corpse');self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.sql('SELECT drop_definition,experience_delta FROM kill_claims'),[(2054,320)])

    def test_pursuit_and_species_damage_on_real_dungeon_ground(self):
        from test_arrows import controls
        for kind,damage in ((161,8),(162,6),(181,42)):
            with self.subTest(kind=kind):
                self.choose(kind);x,y=self.target['x'],self.target['y']
                self.sql('UPDATE characters SET x=?,hp=60',(x+80,))
                with self.running():
                    self.tick(0);frames=[];moved=False
                    for _ in range(100):
                        frames+=self.tick(.066)['frames']
                        moved |= self.target_state()['x']!=x or self.target_state()['y']!=y
                        if self.state['character']['hp']<60:break
                    self.assertEqual(self.state['character']['hp'],60-damage)
                    if kind==162:self.assertTrue(controls(frames))
                    else:self.assertTrue(moved)
                    self.assertEqual(self.sql('SELECT x,y FROM encounters WHERE wire_id=?',(self.target['wire_id'],)),[(x,y)])

    def test_stalled_dungeon_melee_applies_once_and_escape_cancels_windup(self):
        for kind,damage in ((161,8),(181,42)):
            with self.subTest(kind=kind):
                self.choose(kind);x,y=self.target['x'],self.target['y']
                self.sql('UPDATE characters SET x=?,hp=60',(x+48,))
                with self.running():
                    self.tick(0);self.assertEqual(self.brain()['mode'],'windup')
                    self.tick(3);self.assertEqual(self.state['character']['hp'],60-damage)
                    before=self.snapshot();self.tick(0);self.assertEqual(self.snapshot(),before)
                    self.ok('heal');self.tick(.901)
                    self.assertEqual(self.brain()['mode'],'windup')
                    self.pose(x+100,y);before=self.state['character']['hp']
                    self.tick(.351);self.assertEqual(self.state['character']['hp'],before)

    def test_dungeon_arrow_expiry_and_pending_map_discard_old_attacks(self):
        from test_arrows import controls
        self.choose(162);x,y=self.target['x'],self.target['y']
        self.sql('UPDATE characters SET x=?,hp=60',(x+80,))
        with self.running():
            self.tick(0);self.tick(.351);self.assertEqual(self.state['arrows'],1)
            out=self.tick(6.1)
            self.assertIn((2,1),[(r[2],r[6]) for r in controls(out['frames'])])
            self.assertEqual(self.state['character']['hp'],60)
            self.tick(.351);self.assertEqual(self.state['arrows'],1)
            out=self.ok('command',text='home')
            self.assertTrue(controls(out['frames']))
            before=self.snapshot();self.tick(10)
            self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.state['arrows'],0)
            self.packet(READY);self.assertEqual(self.state['character']['map'],'K07')

    def test_forged_loot_and_replayed_place_cannot_mint_or_duplicate(self):
        self.choose(181,1)
        with self.running():
            self.ok('attack',target=self.target['wire_id']);corpse,wire=self.corpse()
            self.packet(struct.pack('<II',0x32c,corpse));before=self.snapshot()
            for definition in (135,2031,191):
                item=dict(wire_id=wire,definition_id=definition,quantity=1)
                self.packet(pickup(item,corpse));self.packet(place(item,0,0,1))
                self.assertEqual(self.snapshot(),before)
            item=dict(wire_id=wire,definition_id=2054,quantity=1)
            self.packet(struct.pack('<II',0x32c,corpse));self.packet(pickup(item,corpse))
            # Disconnect with a held cursor: the trophy remains unclaimed.
        with self.running():
            self.assertEqual(self.sql('SELECT loot_state FROM kill_claims'),[('pending',)])
            self.take(2054);after=self.snapshot()
            self.packet(place(item,0,0,1));self.packet(pickup(item,corpse));self.packet(place(item,0,0,1))
            self.assertEqual(self.snapshot(),after)
        with self.running():
            self.assertEqual(sum(i['definition_id']==2054 for i in self.state['character']['items']),1)

    def test_portal_arrivals_safe_and_each_spawn_reachable(self):
        from collections import deque
        from test_dungeon_navigation import ARRIVALS
        data=json.loads((ROOT/'arcane/data/field-navigation-dungeon-v1.json').read_bytes())
        packed=bytes.fromhex(data['fields']['OLD']['walkable_hex'])
        def clear(x,y):
            return 0<=x<1020 and 0<=y<1020 and bool(packed[(y*1020+x)//8]&(1<<((y*1020+x)%8)))
        todo=deque((x//8,y//8) for x,y in ARRIVALS);seen=set(todo)
        goals={(r['x']//8,r['y']//8) for r in self.rows}
        while todo and goals:
            x,y=todo.popleft();goals.discard((x,y))
            for dx,dy in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(-1,1),(1,-1),(-1,-1)):
                p=(x+dx,y+dy)
                if p not in seen and clear(*p) and clear(x+dx,y) and clear(x,y+dy):
                    seen.add(p);todo.append(p)
        self.assertFalse(goals,'spawns must connect to portal arrivals without cutting blocked corners')
        for row in self.rows:
            self.assertGreater(min((row['x']-x)**2+(row['y']-y)**2 for x,y in ARRIVALS),256**2)
        with self.running():
            self.ok('command',text='travel OLD');self.packet(READY)
            for x,y in ARRIVALS:
                self.ok('travel',destination='OLD',direction=0,kind='teleport',point=[x,y,0]);self.packet(READY)
                hp=self.state['character']['hp']
                for _ in range(10):self.tick(.1)
                self.assertEqual(self.state['character']['hp'],hp)
                self.assertTrue(all(b['mode']=='idle' for b in self.state['monsters'].values()))

    def test_world_emits_original_species_stat_points(self):
        from native_codec import NativeCodec
        from test_native_protocol import NativeProtocolTests
        expected={161:(33,43,50,30),162:(35,45,50,35),181:(98,90,130,195)}
        stats=list(struct.iter_unpack('<II',(ROOT/'inspection/stats.bin').read_bytes()))
        codec=CampaignNativeTests()
        with self.running():
            out=self.ok('command',text='travel OLD');self.packet(READY)
            wire=b''.join(bytes.fromhex(raw) for raw in out['frames'])
            for kind,levels in expected.items():
                row=next(r for r in self.rows if r['definition_id']==kind)
                points=[stats[n][1] for n in levels]
                actor=dict(NativeProtocolTests().character(),id=0,slot=0,npc=True,creature=kind,
                    object_id=row['wire_id'],name={161:'스켈레톤 검사',162:'스켈레톤 궁수',181:'아케론'}[kind],
                    appearance=[11,14,14,12,0,9,0,4,0,0,0,0,0],map='OLD',x=row['x'],y=row['y'],z=0,
                    hp=row['hp'],mp=100,battle_mode=0,base_points=points,knowledge_xp=None,items=None)
                raw=codec.rust(op='player',character=actor,preview=False)
                self.assertIn(struct.pack('<IBH',row['wire_id'],2,6)+raw+b'\0',wire)
                obj,_=NativeCodec().read_player(raw)
                self.assertEqual(struct.unpack_from('<4f',obj,0x4524),tuple(points))


@unittest.skipUnless((ROOT/'inspection/extracted/Program_Executable_Files/Main.exe').is_file()
    and (ROOT/'inspection/shop-protocol-research/shop_refresh_probe.py').is_file(),
    'preserved native assets and research fixtures required')
class CampaignNativeTests(unittest.TestCase):
    def rust(self,**request):
        result=subprocess.run([str(COMPAT)],input=json.dumps(request)+'\n',text=True,encoding='utf-8',
            capture_output=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        return bytes.fromhex(json.loads(result.stdout)['ok'])

    def test_original_loot_factory_full_inventory_stock_and_drag(self):
        from native_codec import NativeCodec,OBJ,ARC,BUF
        from test_native_inventory import NativeInventoryTests
        from test_native_protocol import NativeProtocolTests
        from arcane.world_protocol import UNASSIGNED_ID,event
        from unicorn import UC_HOOK_CODE
        sys.path.insert(0,str(ROOT/'inspection/shop-protocol-research'))
        import shop_refresh_probe as bag_probe
        helper=NativeInventoryTests()
        for kind in (2031,2033,2054):
            with self.subTest(kind=kind):
                c,player,ui,potion,map_pointer,oid,bag,quick=helper.fixture(2,20)
                for address in (0x468f70,0x468ad0):
                    c.uc.hook_add(UC_HOOK_CODE,lambda *a:c.ret(0),begin=address,end=address)
                item=dict(wire_id=100000101,definition_id=kind,quantity=1,container=0,slot=1,color=0)
                add=self.rust(op='live_item_add',player=player,item=item)
                helper.dispatch(c,player,[add]);pointer=c.get(bag+4)
                self.assertEqual(c.get(pointer+0x48),item['wire_id'])
                self.assertEqual(int.from_bytes(c.uc.mem_read(pointer+0x22,2),'little'),kind)
                c.reading=False;c.put(ARC+0x14,0);c.put(ARC+0x24,BUF);c.put(ARC+0x28,BUF+100000)
                c.call(0x472710,OBJ,[ARC]);data=bytes(c.uc.mem_read(BUF,c.get(ARC+0x24)-BUF))
                expected=struct.pack('<IHH',item['wire_id'],kind,1)+bytes(10)
                self.assertIn(expected,data)
                character=NativeProtocolTests().character();character['items']=[dict(item)]
                raw=self.rust(op='player',character=character,preview=False)
                parsed=NativeCodec();parsed.read_player(raw)
                p=parsed.get(parsed.get(OBJ+0x40c8)+4)
                self.assertEqual(parsed.get(p+0x48),item['wire_id'])
                self.assertEqual(self.rust(op='stock_body',npc=bag_probe.OWNER,stock=bag_probe.STOCK_ID,maximum=1,definition=kind),
                    bag_probe.stock_wire(bag_probe.STOCK_ID,kind,1,color=0))
                c.reading=True;c.put(ui+0x1800,pointer)
                helper.dispatch(c,player,[event(player,0x20,struct.pack('<5I',item['wire_id'],item['wire_id'],kind,1,player)),
                    event(player,0x0e,struct.pack('<IIBBBB',item['wire_id'],UNASSIGNED_ID,0,2,19,1))])
                self.assertEqual(c.get(quick+19*4),pointer);self.assertEqual(c.get(bag+4),0)

    def test_original_corpse_to_bag_and_quick_for_bone_and_blood(self):
        sys.path.insert(0,str(ROOT/'inspection/shop-protocol-research'))
        import shop_refresh_probe as bag_probe
        for kind,loot in ((150,2033),(161,2031),(162,2031),(181,2054)):
            for destination,slot in ((0,0),(2,20)):
                with self.subTest(kind=kind,destination=destination):
                    bag_probe.case_corpse_transfer(destination,slot,loot,kind)


if __name__=='__main__':unittest.main()
