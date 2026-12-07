"""Version 1.5.0: bank native pane, migration and transactional cross-city storage.
All saves are disposable; no GUI or real character is used.
"""
from contextlib import closing
import copy,hashlib,json,sqlite3,struct,subprocess,sys,unittest,socket
from pathlib import Path
import test_fireball as fireball
import test_rust_migration as migration
from test_rust_world import READY,pickup,place
from test_local_world import target_action
from test_native_menu import body_request
from arcane import client_frontier_patch as patch
from arcane.client_image import verify_windows_image_bytes
from prepare_runtime import SOURCE,build_client

ROOT=Path(__file__).resolve().parents[1]
SERVER=ROOT/'arcane/rust/target/debug/arcane-server.exe'
FLAGS=('--bank','--native-dialogue','--monster-ai','--projectile-control','--arrow-control')

class BankNativeTests(unittest.TestCase):
    def test_exact_image_reverse_validation_and_original_three_item_contract(self):
        raw,_=build_client((SOURCE/'Main.exe').read_bytes(),equipment_sale=True,frontier=True,
            infected=True,casters=True,pashat=True,ice=True,bank=True)
        patch.verify_bank_patch(raw);verify_windows_image_bytes(raw)
        for offset in (patch.BANK_CODE_RAW,patch.BANK_CODE_RAW+511,patch.BANK_OK_SITE-0x400000,
                       patch.BANK_CLOSE_SITE-0x400000,0x1000,len(raw)-1):
            changed=bytearray(raw);changed[offset]^=1
            with self.subTest(offset=offset),self.assertRaises(ValueError):patch.verify_bank_patch(changed)
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import bank_probe
        result={};bank_probe(result)
        self.assertEqual([r['definition'] for r in result['cases']],[135,191,50])
        self.assertTrue(all(r['bank_reload'] and r['returned_to_bag'] and r['ok_flag_after']==1
                            and r['x_flag_after']==0 for r in result['cases']))

    def test_ok_and_scrollbar_x_close_correct_pane_once_and_exit_does_not_echo(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import bank_fixture
        for kind in ('ok','x','server_exit','offline'):
            with self.subTest(kind=kind):
                c,ch,owner,oid,p,ui,bag,bank,item=bank_fixture(135)
                base=patch.BANK_CODE_VA&~4095;c.uc.mem_map(base,4096)
                c.uc.mem_write(patch.BANK_CODE_VA,patch.bank_code());c.extra_code_range=(base,base+4096)
                for site,body in ((patch.BANK_CLOSE_SITE,patch.shop._jump(patch.BANK_CLOSE_SITE,patch.BANK_CODE_VA,6)),
                    (patch.BANK_OK_SITE,patch.shop._call(patch.BANK_OK_SITE,patch.BANK_CLOSE_SITE))):
                    c.uc.mem_write(site,body);c.uc.ctl_remove_cache(site,site+len(body))
                c.call(0x4190d0,0,[0]);c.outbound.clear();c.put(p+0x3fa8,1)
                if kind=='offline':c.put(0x58cca8,0)
                if kind=='server_exit':
                    # The original Exit clears3fa8 before its pane closer485110.
                    c.put(p+0x3fa8,0);c.call(0x485110,p)
                elif kind=='x':
                    panel=c.get(ui+0x1240)
                    x=(c.get(panel+8)+c.get(panel+16))//2;y=c.get(panel+12)-27
                    hit=c.call(0x426ee0,panel,[x,y]);self.assertEqual(hit,2)
                    c.call(0x42e880,ui,[27,hit])
                else:c.call(0x42e5b0,ui,[582,549,0,1700,27])
                self.assertEqual(c.get(c.get(ui+0x11c0)),0)
                self.assertEqual(c.outbound,[body_request('닫기')] if kind in ('ok','x') else [])

    def test_previous_pane_operation_does_not_change_original_bank_transfer(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import bank_fixture
        from arcane.world_protocol import event
        for operation in range(4):
            with self.subTest(operation=operation):
                c,ch,owner,oid,p,ui,bag,bank,item=bank_fixture(135)
                c.call(0x4190d0,0,[0]);c.put(ui+0xf4,operation);c.outbound.clear()
                for x,y,message,destination in ((18,463,1702,3),(343,463,1708,0)):
                    c.put(ui+0xf4,operation)
                    c.dispatch(owner,[event(owner,0x20,struct.pack('<5I',oid,oid,135,1,owner))])
                    c.call(0x42e5b0,ui,[x,y,0,message,27])
                    self.assertEqual(c.outbound[-1],struct.pack('<IBIIBBBB',0x232,0,oid,0x7fffffff,operation,destination,0,1))
                    c.dispatch(owner,[event(owner,0x0e,c.outbound[-1][5:])])
                    self.assertEqual(c.get(bank),item if destination==3 else 0)
                    self.assertEqual(c.get(bag+4),item if destination==0 else 0)

    def test_original_partial_deposit_and_withdraw_merge_keep_native_identity(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import bank_fixture
        from arcane.world_protocol import event
        from unicorn import UC_HOOK_CODE
        c,ch,owner,oid,p,ui,bag,bank,item=bank_fixture(191)
        for address,cleanup in ((0x468ad0,0),(0x41a7f0,0),(0x489e60,8)):
            c.uc.hook_add(UC_HOOK_CODE,lambda *_,n=cleanup:c.ret(n),begin=address,end=address)
        c.put(item+0x9c,5,2);c.call(0x4190d0,0,[0]);c.outbound.clear()
        # Execute the quantity dialog's original sender, then BANK's drop callback.
        c.put(ui+0x1800,item);c.call(0x449940,0x58cc88,[item,2])
        self.assertEqual(c.outbound[-1],struct.pack('<IB5I',0x23e,0,oid,oid,191,2,owner))
        fresh=100000200
        try:c.dispatch(owner,[event(owner,0x20,struct.pack('<5I',oid,fresh,191,2,owner))])
        except Exception as e:raise AssertionError((str(e),list(c.recent))) from e
        held=c.get(ui+0x12e8);self.assertNotEqual(held,item)
        c.call(0x42e5b0,ui,[18,463,0,1702,27])
        self.assertEqual(c.outbound[-1],struct.pack('<IBIIBBBB',0x232,0,fresh,oid,0,3,0,0))
        c.dispatch(owner,[event(owner,0x0e,c.outbound[-1][5:])])
        self.assertEqual(c.get(bank),held);self.assertEqual(c.get(bag+4),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),3)
        c.put(ui+0x1800,held);c.call(0x449940,0x58cc88,[held,1])
        clone=100000201;c.dispatch(owner,[event(owner,0x20,struct.pack('<5I',fresh,clone,191,1,owner))])
        c.call(0x42e5b0,ui,[343,463,0,1708,27])
        self.assertEqual(c.outbound[-1],struct.pack('<IBIIBBBB',0x232,0,clone,fresh,0,0,0,0))
        c.dispatch(owner,[event(owner,0x0e,c.outbound[-1][5:])])
        self.assertEqual(c.get(bank),held);self.assertEqual(c.get(bag+4),item)
        self.assertEqual(int.from_bytes(c.uc.mem_read(item+0x9c,2),'little'),4)
        self.assertEqual(int.from_bytes(c.uc.mem_read(held+0x9c,2),'little'),1)
        self.assertEqual(c.call(0x4cca00,0x58cd28,[clone]),0)
        self.assertEqual(tuple(c.get(ui+o) for o in (0x12e8,0x12f0,0x1800)),(0,0,0))

class BankWorldTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    def setUp(self):
        fireball.FireballTests.setUp(self)
        self.migrate('migrate-bank-store')
        self.sql("UPDATE characters SET map='K07',x=1536,y=2768,battle_mode=0")
    def migrate(self,command='migrate-bank-store',success=True):
        p=subprocess.run([str(SERVER),command,'--save',str(self.path)],capture_output=True,
            text=True,encoding='utf-8',timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode==0,success,p.stdout+p.stderr)
        return json.loads(p.stdout) if success else p
    def running(self):return fireball.FireballTests.running(self,FLAGS)
    def open_bank(self,key='K07/chris'):
        npc=self.sql('SELECT wire_id FROM npc_instances WHERE npc_key=?',(key,))[0][0]
        c=self.state['character'];self.packet(target_action(2,npc,x=c['x'],y=c['y']))
        self.assertEqual(self.state['native']['action_key'],'물품 보관')
        out=self.packet(body_request('물품 보관'))
        self.assertIn(b'DoBank()',b''.join(bytes.fromhex(f) for f in out['frames']))
        self.assertEqual(self.state['native']['phase'],'BANK')
    def item(self,definition=191,container=None):
        return next(i for i in self.state['character']['items'] if i['definition_id']==definition
                    and (container is None or i['container']==container))
    def move(self,item,destination,count=None):
        self.packet(pickup(item,self.character['object_id'],count))
        held=self.state['held_item'];self.assertIsNotNone(held)
        original=held.get('original');cursor={k:v for k,v in held.items() if k not in ('original','corpse_id')}
        out=self.packet(place(cursor,destination,0,0 if original else 1,
            other=item['wire_id'] if original else 0x7fffffff))
        self.assertIsNone(self.state['held_item']);self.assertEqual(self.state['native']['phase'],'BANK')
        return out
    def native_roundtrip(self):
        sys.path.insert(0,str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import SkillCodec
        character=self.state['character']
        binary=ROOT/'arcane/rust/target/debug/arcane-compat.exe'
        result=subprocess.run([str(binary)],input=json.dumps(dict(op='player',character=character,preview=False))+'\n',
            text=True,encoding='utf-8',capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        wire=bytes.fromhex(json.loads(result.stdout)['ok'])
        c=SkillCodec();c.construct();c.read_into(wire)
        self.assertEqual(c.write_actor(),wire)
        self.assertEqual(c.get(c.actor+0x4384),42)
        array=c.get(c.actor+0x4380)
        native=[]
        for slot in range(42):
            if ptr:=c.get(array+slot*4):native.append((c.get(ptr+0x48),int.from_bytes(c.uc.mem_read(ptr+0x9c,2),'little'),slot))
        expected=[(i['wire_id'],i['quantity'],i['slot']) for i in character['items'] if i['container']==3]
        self.assertEqual(native,expected)
    def test_whole_partial_cancel_cross_city_and_cold_serialization(self):
        with self.running():
            self.open_bank();item=copy.deepcopy(self.item());original_id=item['wire_id']
            self.move(item,3,count=2);self.native_roundtrip()
            self.assertEqual((self.item(container=0)['quantity'],self.item(container=3)['quantity']),(3,2))
            self.move(copy.deepcopy(self.item(container=0)),3)
            stored=copy.deepcopy(self.item(container=3));self.assertEqual(stored['quantity'],5)
            self.assertEqual(sum(i['quantity'] for i in self.state['character']['items'] if i['definition_id']==191),5)
            self.packet(pickup(stored,self.character['object_id'],2))
            self.packet(body_request('닫기'));self.assertIsNone(self.state['held_item'])
            self.packet(struct.pack('<I',0x383));self.assertIsNone(self.state['native'])
            self.assertEqual(self.item(container=3),stored)
        self.sql("UPDATE characters SET map='I09',x=4832,y=6592")
        with self.running():
            self.open_bank('I09/farhad');self.assertEqual(self.item(container=3),stored);self.native_roundtrip()
            self.move(stored,0);self.assertEqual(self.item(container=0)['quantity'],5)
            self.assertFalse(any(i['container']==3 for i in self.state['character']['items']))
        self.assertEqual(self.migrate()['backup'],None)

    def test_food_metadata_equipment_and_remote_use_rejected(self):
        self.sql("INSERT INTO items VALUES(110000100,1,135,1,0,10,255,NULL)")
        self.sql('INSERT INTO medicine_items VALUES(110000100,493,1)')
        self.sql('UPDATE item_allocator SET next_item_id=110000101')
        # A starter wearable has a permanent identity and exact color contract.
        self.sql('UPDATE items SET container=0,slot=11 WHERE definition_id=105')
        with self.running():
            self.open_bank();self.move(copy.deepcopy(self.item(135)),3);self.move(copy.deepcopy(self.item(105)),3)
            self.native_roundtrip();expected=copy.deepcopy(self.state['character']);self.packet(body_request('닫기'));self.packet(struct.pack('<I',0x383))
            before=self.snapshot();self.packet(pickup(self.item(135),self.character['object_id']))
            self.assertIsNone(self.state['held_item']);self.assertEqual(self.snapshot(),before)
        self.assertEqual(self.sql('SELECT * FROM medicine_items'),[(110000100,493,1)])
        with self.running():
            self.open_bank();self.move(copy.deepcopy(self.item(135)),0);self.move(copy.deepcopy(self.item(105)),0)
            self.assertEqual(self.sql('SELECT * FROM medicine_items'),[(110000100,493,1)])

    def test_full_bank_failure_and_transaction_rollback_preserve_item(self):
        for slot in range(42):self.sql('INSERT INTO items VALUES(?,1,135,1,3,?,255,NULL)',(110000000+slot,slot))
        self.sql('UPDATE item_allocator SET next_item_id=110000100')
        with self.running():
            self.open_bank();before=self.snapshot();self.packet(pickup(self.item(),self.character['object_id']))
            self.packet(place(self.state['held_item'],3,0,1));self.assertIsNone(self.state['held_item'])
            self.assertEqual(self.snapshot(),before)
        self.sql('DELETE FROM items WHERE container=3')
        with self.running():
            self.open_bank();self.packet(pickup(self.item(),self.character['object_id']))
            self.sql("CREATE TRIGGER fail_bank AFTER UPDATE OF container ON items BEGIN SELECT RAISE(ABORT,'bank'); END")
            before=self.snapshot();out=self.request('packet',hex=place(self.state['held_item'],3,0,1).hex())
            self.assertIn('error',out);self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER fail_bank')
            self.packet(place(self.state['held_item'],3,0,1));self.assertIsNone(self.state['held_item'])

    def test_map_identity_full_bag_and_forged_destination_preserve_items(self):
        with self.running():
            self.open_bank();item=copy.deepcopy(self.item(803));self.move(item,3)
            self.native_roundtrip()
            self.packet(pickup(self.item(803),self.character['object_id']))
            before=self.snapshot();self.packet(place(self.state['held_item'],2,0,1))
            self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['held_item'])
        # Every bag cell is occupied: withdrawal must leave the stored map intact.
        used={r[0] for r in self.sql('SELECT slot FROM items WHERE container=0')}
        for slot in set(range(42))-used:
            self.sql('INSERT INTO items VALUES(?,1,135,1,0,?,255,NULL)',(110001000+slot,slot))
        self.sql('UPDATE item_allocator SET next_item_id=110002000')
        with self.running():
            self.open_bank();before=self.snapshot()
            self.packet(pickup(self.item(803),self.character['object_id']))
            self.packet(place(self.state['held_item'],0,0,1))
            self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['held_item'])
        self.sql('DELETE FROM items WHERE wire_id=110001000')
        with self.running():
            self.open_bank();self.move(copy.deepcopy(self.item(803)),0)
            self.assertEqual(self.item(803)['wire_id'],item['wire_id']);self.native_roundtrip()

    def test_rest_preserves_open_bank_and_timeout_cancels_cursor(self):
        self.sql('UPDATE characters SET hp=20,mp=0')
        with self.running():
            self.open_bank();self.tick(10.01)
            self.assertEqual(self.state['native']['phase'],'BANK')
            self.assertEqual(self.state['character']['mp'],0)
            stored=copy.deepcopy(self.item());self.packet(pickup(stored,self.character['object_id'],2))
            self.tick(301)
            self.assertIsNone(self.state['held_item'])
            self.assertNotEqual((self.state.get('native') or {}).get('state'),'OPEN')
            self.assertEqual(self.item(),stored)

    def test_older_client_cannot_open_bank_in_upgraded_save(self):
        with fireball.FireballTests.running(self,FLAGS[1:]):
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/chris'")[0][0]
            before=self.snapshot();self.packet(target_action(2,npc,x=1536,y=2768))
            out=self.packet(body_request('물품 보관'))
            self.assertNotIn(b'DoBank()',b''.join(bytes.fromhex(f) for f in out['frames']))
            self.assertEqual(self.snapshot(),before)

class BankMigrationTests(unittest.TestCase):
    setUpClass=classmethod(migration.RustMigrationTests.setUpClass.__func__)
    setUp=migration.RustMigrationTests.setUp
    seed=migration.RustMigrationTests.seed
    check_backup=migration.RustMigrationTests.check_backup
    run_command=migration.RustMigrationTests.run_command
    def test_upgrade_keeps_food_metadata_verified_backup_and_idempotence(self):
        self.seed(7,owners=1);self.run_command('migrate-ice-store')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('INSERT INTO items VALUES(110000100,1,135,1,0,10,255,NULL)')
            db.execute('INSERT INTO medicine_items VALUES(110000100,493,1)');db.commit()
        before=migration.snapshot(self.path,schema=True)
        result=self.run_command('migrate-bank-store');self.check_backup(result['backup'],before)
        after=migration.snapshot(self.path,schema=True)
        self.assertEqual(after['medicine_items'],before['medicine_items'])
        self.assertEqual(after['items'],before['items']);self.assertEqual(after['user_version'],31)
        self.assertIsNone(self.run_command('migrate-bank-store')['backup'])
        self.assertEqual(migration.snapshot(self.path,schema=True),after)
    def test_old_versions_upgrade_to_bank_without_losing_rows(self):
        for version,upgrade in ((0,None),(1,None),(6,None),(7,None),(12,'nutrition'),(23,'mobility'),(30,'ice')):
            with self.subTest(version=version):
                self.path=self.root/('matrix'+str(version))/'save.sqlite3'
                self.path.parent.mkdir(parents=True,exist_ok=True)
                if version:
                    self.seed(min(version,7),owners=1)
                    if upgrade:self.run_command('migrate-'+upgrade+'-store')
                before=migration.snapshot(self.path,schema=True) if version else None
                report=self.run_command('migrate-bank-store')
                self.assertEqual((report['from_version'],report['to_version']),(version,31))
                if before:
                    self.check_backup(report['backup'],before)
                    after=migration.snapshot(self.path,schema=True)
                    if version>=7:
                        expected=copy.deepcopy(before['items'])
                        if version<16:
                            for item in expected:
                                if item['definition_id']==108:item['color']=255
                        self.assertEqual(after['items'],expected)
                self.assertIsNone(self.run_command('migrate-bank-store')['backup'])

    def test_custom_schema_and_failed_rebuild_roll_back(self):
        for index,mutation in enumerate(('CREATE INDEX custom_bank ON items(container)',
                                         'CREATE TABLE bank_items_new(block INTEGER)',
                                         'CREATE TABLE custom_bank_ref(item INTEGER REFERENCES items(wire_id) ON DELETE CASCADE)',
                                         'CREATE TABLE custom_medicine_ref(item INTEGER REFERENCES medicine_items(wire_id) ON DELETE CASCADE)')):
            self.path=self.root/str(index)/'save.sqlite3';self.seed(7,owners=1);self.run_command('migrate-ice-store')
            with closing(sqlite3.connect(self.path)) as db:db.execute(mutation);db.commit()
            before=migration.snapshot(self.path,schema=True)
            self.run_command('migrate-bank-store',success=False)
            self.assertEqual(migration.snapshot(self.path,schema=True),before)

class BankTcpTests(unittest.TestCase):
    from test_mana_recovery import RecoveryTcpTests as Base
    @classmethod
    def setUpClass(cls):
        import tempfile
        import os
        cls.binary=Path(os.environ.get("ARCANE_RUST_SERVER_TEST_BINARY",SERVER))
        if not cls.binary.is_file():raise ValueError("Explicit bank server binary missing")
        cls.assets=tempfile.TemporaryDirectory();cls.addClassCleanup(cls.assets.cleanup)
        cls.runtime={}
        for level in (7,17,18):
            if level==7:raw,_=build_client((SOURCE/'Main.exe').read_bytes(),arrows=False)
            else:raw,_=build_client((SOURCE/'Main.exe').read_bytes(),equipment_sale=True,frontier=True,
                infected=True,casters=True,pashat=True,ice=True,bank=level==18)
            path=Path(cls.assets.name)/f'client-{level}.exe';path.write_bytes(raw);cls.runtime[level]=path
    setUp=Base.setUp
    server=Base.server
    connected=Base.connected
    exchange=Base.exchange
    enter=Base.enter
    sql=fireball.FireballTests.sql
    snapshot=Base.snapshot
    def open_bank(self,sock,key='K07/chris',x=1536,y=2768):
        npc=self.sql('SELECT wire_id FROM npc_instances WHERE npc_key=?',(key,))[0][0]
        self.exchange(sock,target_action(2,npc,x=x,y=y),fragmented=True)
        out=self.exchange(sock,body_request('물품 보관'),fragmented=True)
        self.assertIn(b'DoBank()',b''.join(out))
    def test_fragmented_commit_lost_reply_replay_restart_and_old_runtime(self):
        from arcane.arcane_protocol import frame
        self.store.claim_grant(self.character['id'])
        self.sql('UPDATE characters SET x=1536,y=2768')
        def item():
            row=self.sql('SELECT wire_id,definition_id,quantity,container,slot,color FROM items WHERE definition_id=191')[0]
            return dict(zip(('wire_id','definition_id','quantity','container','slot','color'),row))
        with self.server(level=18):
            self.assertTrue(self.ready['client_features']['bank'])
            self.assertEqual(self.sql('PRAGMA user_version'),[(31,)])
            with self.connected() as sock:
                self.enter(sock);self.open_bank(sock);pot=item()
                self.exchange(sock,pickup(pot,self.character['object_id']),fragmented=True)
                committed=place(pot,3,0,1)
                sock.sendall(frame(b'#',committed));sock.shutdown(socket.SHUT_WR)
                while sock.recv(65536):pass # discard all ACKs, then prove durable state
            self.assertEqual((item()['container'],item()['quantity']),(3,5))
            with self.connected() as sock:
                self.enter(sock);before=self.snapshot()
                self.exchange(sock,committed,committed,fragmented=True)
                self.assertEqual(self.snapshot(),before)
        self.sql("UPDATE characters SET map='I09',x=4832,y=6592")
        with self.server(level=18),self.connected() as sock:
            self.enter(sock);self.open_bank(sock,'I09/farhad',4832,6592);pot=item()
            self.exchange(sock,pickup(pot,self.character['object_id']),fragmented=True)
            self.exchange(sock,place(pot,0,0,1),fragmented=True)
            self.assertEqual((item()['container'],item()['quantity']),(0,5))
        with self.server(level=17),self.connected() as sock:
            self.enter(sock);before=self.snapshot()
            npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='I09/farhad'")[0][0]
            self.exchange(sock,target_action(2,npc,x=4832,y=6592))
            out=self.exchange(sock,body_request('물품 보관'))
            self.assertNotIn(b'DoBank()',b''.join(out));self.assertEqual(self.snapshot(),before)
        self.sql("UPDATE characters SET map='K07',x=1536,y=2768")
        with self.server(level=7),self.connected() as sock:
            self.enter(sock);self.exchange(sock)
            self.assertEqual(self.sql("SELECT count(*) FROM npc_instances WHERE npc_key='K07/chris'"),[(1,)])
            self.assertEqual((item()['container'],item()['quantity']),(0,5))

if __name__=='__main__':unittest.main()
