"""Rust schema-7 and TCP migration acceptance using disposable databases only."""
from contextlib import closing, contextmanager
import copy
import hashlib
import json
import os
from pathlib import Path
import queue
import socket
import sqlite3
import struct
import subprocess
import tempfile
import threading
import unittest

from arcane.arcane_protocol import cstring, frame
from arcane.character_store import CharacterStore, SaveError, SaveLease
from arcane.world_protocol import character_list

ROOT=Path(__file__).resolve().parents[1]
APPEARANCE=[15,16,17,18,0,9,3,4,0,0,0,5,7]
LOGIN=frame(b'#',struct.pack('<I',0x200)+cstring('local')+cstring('local'))


def receive(sock):
    def exact(n):
        data=b''
        while len(data)<n:
            part=sock.recv(n-len(data))
            if not part: raise EOFError('server closed before frame completed')
            data+=part
        return data
    header=exact(5)
    return header+exact(struct.unpack_from('<I',header,1)[0]-5)


class RustStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-server.exe' if os.name=='nt' else 'arcane-server')
        if not cls.binary.is_file():
            raise unittest.SkipTest('Rust server absent; run python tools/run_tests.py --suite rust')

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'save.sqlite3'

    def run_store(self,requests,path=None,success=True):
        result=subprocess.run([str(self.binary),'check-store','--save',str(path or self.path)],
            input=''.join(json.dumps(r)+'\n' for r in requests),encoding='utf-8',text=True,
            capture_output=True,timeout=15,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if not success:
            self.assertNotEqual(result.returncode,0)
            return result
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stderr,'')
        lines=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(lines[0],{'ready':True})
        self.assertEqual(len(lines),len(requests)+1)
        return lines[1:]

    @contextmanager
    def process(self,mode):
        args=[str(self.binary),mode,'--save',str(self.path)]
        if mode=='serve': args+=['--port','0']
        p=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            text=True,encoding='utf-8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        ready=queue.Queue()
        threading.Thread(target=lambda:ready.put(p.stdout.readline()),daemon=True).start()
        try:
            line=ready.get(timeout=10)
            self.assertTrue(line,'server exited before ready')
            yield p,json.loads(line)
        finally:
            try:
                out,err=p.communicate('shutdown\n' if mode=='serve' else '',timeout=5)
            except subprocess.TimeoutExpired:
                p.kill(); out,err=p.communicate()
                self.fail('Rust process did not release its sessions and lease')
            self.last_stderr=err
            self.assertEqual(p.returncode,0,err)

    def create_request(self,slot=0,name='아케인',appearance=None):
        return dict(op='create',slot=slot,name=name,appearance=appearance or APPEARANCE)

    def compare_character(self,actual,expected):
        for key in ('id','slot','object_id','name','map','appearance','x','y','z','hp','mp','battle_mode',
                    'revision','gold','experience','kills','base_points','base_levels','knowledge_xp','max_mp',
                    'map_container','map_slot'):
            self.assertEqual(actual[key],json.loads(json.dumps(expected[key])),key)
        item_keys=('wire_id','definition_id','quantity','container','slot','color')
        self.assertEqual(actual['items'],[{k:item[k] for k in item_keys} for item in expected['items']])
        self.assertEqual(actual['active_effects'],[{k:e[k] for k in ('ability_id','state')} for e in expected['active_effects']])
        self.assertEqual(actual['effects'],expected['active_effects'])

    def test_rust_initializes_exact_v7_schema_readable_by_python(self):
        created=self.run_store([self.create_request()])[0]['ok']
        oracle_path=Path(self.temp.name)/'oracle.sqlite3'
        oracle=CharacterStore(oracle_path)
        expected=oracle.create(0,'아케인',APPEARANCE)
        self.compare_character(created,expected)
        reopened=CharacterStore(self.path)
        self.compare_character(created,reopened.get(0))
        with closing(sqlite3.connect(self.path)) as actual,closing(sqlite3.connect(oracle_path)) as expected_db:
            sql="SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            normalized=lambda db:[(name,' '.join(ddl.split())) for name,ddl in db.execute(sql)]
            self.assertEqual(normalized(actual),normalized(expected_db))
            self.assertEqual(actual.execute('PRAGMA user_version').fetchone()[0],7)
            self.assertEqual(actual.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(actual.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_python_v21_save_read_and_preview_match(self):
        store=CharacterStore(self.path)
        c=store.create(0,'문트용사',APPEARANCE)
        c=store.claim_grant(c['id'])
        c.update(map='L12',x=4752,y=3136,hp=28,experience=70,kills=7)
        store.save(c)
        actual=self.run_store([dict(op='get',slot=0)])[0]['ok']
        self.compare_character(actual,store.get(0))
        with self.process('serve') as (_,ready):
            with socket.create_connection(('127.0.0.1',ready['listening']),timeout=3) as sock:
                receive(sock); sock.sendall(LOGIN)
                self.assertEqual(receive(sock),character_list(store.list()))

    def test_idempotent_create_revision_save_reconnect_and_conflicts(self):
        c=self.run_store([self.create_request()])[0]['ok']
        update=copy.deepcopy(c); update.update(map='L12',x=4700,y=3136,hp=26,experience=80,kills=3)
        result=self.run_store([dict(op='save',character=update),dict(op='save',character=update),
            self.create_request(),self.create_request(name='Other'),self.create_request(slot=1),dict(op='get',slot=0)])
        self.assertEqual(result[0]['ok']['revision'],1)
        self.assertIn('error',result[1]); self.assertIn('error',result[3]); self.assertIn('error',result[4])
        self.assertEqual(result[0],result[2]); self.assertEqual(result[0],result[5])
        saved=CharacterStore(self.path).get(0)
        self.compare_character(result[0]['ok'],saved)

    def test_sql_failure_rolls_back_character_and_all_seed_rows(self):
        store=CharacterStore(self.path)
        with store.connect() as db:
            db.execute("CREATE TRIGGER reject_seed BEFORE INSERT ON knowledge_progress WHEN NEW.knowledge_id=5 BEGIN SELECT RAISE(ABORT,'injected'); END")
        result=self.run_store([self.create_request(),dict(op='list')])
        self.assertIn('error',result[0]); self.assertEqual(result[1],{'ok':[]})
        with closing(sqlite3.connect(self.path)) as db:
            for table in ('characters','items','inventory_grants','knowledge_progress','base_stat_progress'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
            self.assertEqual(db.execute('SELECT next_item_id FROM item_allocator').fetchone()[0],100000000)

    def test_future_and_legacy_schemas_refused_without_db_changes(self):
        CharacterStore(self.path)
        for version in (6,999):
            with closing(sqlite3.connect(self.path)) as db: db.execute(f'PRAGMA user_version={version}')
            before=hashlib.sha256(self.path.read_bytes()).hexdigest()
            result=self.run_store([],success=False)
            self.assertIn('unsupported save schema',result.stderr)
            self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),before)

    def test_python_and_rust_exclusive_save_lease_interoperate(self):
        store=CharacterStore(self.path)
        with SaveLease(self.path):
            result=self.run_store([],success=False)
            self.assertIn('already in use',result.stderr)
        with self.process('check-store'):
            with self.assertRaises(SaveError):
                with SaveLease(self.path): pass
            second=self.run_store([],success=False)
            self.assertIn('already in use',second.stderr)
        with SaveLease(self.path): self.assertEqual(store.list(),[])

    def test_corrupt_inventory_or_knowledge_is_not_silently_repaired(self):
        store=CharacterStore(self.path); c=store.create(0,'검사',APPEARANCE)
        with store.connect() as db:
            db.execute('DELETE FROM knowledge_progress WHERE owner_id=? AND knowledge_id=20',(c['id'],))
        before=self.path.read_bytes()
        self.assertIn('error',self.run_store([dict(op='list')])[0])
        self.assertEqual(self.path.read_bytes(),before)
        with store.connect() as db:
            db.execute('INSERT INTO knowledge_progress VALUES(?,20,100)',(c['id'],))
            db.execute('UPDATE items SET color=99 WHERE wire_id=?',(2000000+c['id']*32,))
        before=self.path.read_bytes()
        self.assertIn('error',self.run_store([dict(op='get',slot=0)])[0])
        self.assertEqual(self.path.read_bytes(),before)

    def test_tcp_login_create_retry_reconnect_and_bounded_scope(self):
        with self.process('serve') as (_,ready):
            self.assertFalse(ready['world_ready'])
            address=('127.0.0.1',ready['listening'])
            with socket.create_connection(address,timeout=3) as sock:
                self.assertEqual(receive(sock),bytes.fromhex('250a0000004401000000'))
                for byte in LOGIN: sock.sendall(bytes([byte]))
                self.assertEqual(receive(sock),character_list([]))
                creation=frame(b'#',struct.pack('<IBB',0x21a,0,0)+b'\0'*5+cstring('용사')+bytes(APPEARANCE))
                sock.sendall(creation); created=receive(sock)
                # Python opens only a read snapshot of this disposable DB.
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(db.execute('SELECT name FROM characters').fetchone()[0],'용사')
                sock.sendall(creation); self.assertEqual(receive(sock),created)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                self.assertIn('로그인과 캐릭터 생성만 지원'.encode('cp949'),receive(sock))
            with socket.create_connection(address,timeout=3) as sock:
                receive(sock); sock.sendall(LOGIN); self.assertEqual(receive(sock),created)
        saved=CharacterStore(self.path).get(0)
        self.assertEqual(saved['revision'],0)
        self.assertEqual(saved['name'],'용사')

    def test_tcp_bad_password_duplicate_login_and_malformed_isolation(self):
        secret='private-test-password'
        with self.process('serve') as (_,ready):
            address=('127.0.0.1',ready['listening'])
            with socket.create_connection(address,timeout=3) as sock:
                receive(sock)
                sock.sendall(frame(b'#',struct.pack('<I',0x200)+cstring('local')+cstring(secret)))
                self.assertIn('비밀번호가 틀립니다'.encode('cp949'),receive(sock))
                sock.sendall(LOGIN+LOGIN); self.assertEqual(receive(sock),character_list([]))
                self.assertEqual(sock.recv(1),b'')
            with socket.create_connection(address,timeout=3) as sock:
                receive(sock); sock.sendall(b'#\xff\xff\xff\xff'); self.assertEqual(sock.recv(1),b'')
            with socket.create_connection(address,timeout=3) as sock:
                receive(sock); sock.sendall(LOGIN); self.assertEqual(receive(sock),character_list([]))
        self.assertNotIn(secret,self.last_stderr)
        self.assertNotIn(secret.encode().hex(),self.last_stderr)

    def snapshot(self,path):
        with closing(sqlite3.connect(path)) as db:
            result={}
            tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            for table in tables:
                columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')') if r[1] not in ('created_at','updated_at')]
                rows=db.execute('SELECT '+','.join(columns)+' FROM '+table).fetchall()
                # Independently generated timestamps/receipts must retain their
                # presence; their format and stability are checked separately.
                rows=[tuple('<generated>' if key in ('accepted_at','completed_at','completion_receipt') and value is not None else value
                            for key,value in zip(columns,row)) for row in rows]
                result[table]=sorted(rows,key=repr)
            return result

    def test_inventory_and_potion_sequence_matches_python_entire_database(self):
        oracle=CharacterStore(Path(self.temp.name)/'oracle.sqlite3')
        reference=oracle.create(0,'인벤토리',APPEARANCE)
        # Clone the disposable reference so timestamp/JSON presentation matches.
        self.path.write_bytes(oracle.path.read_bytes())
        c=oracle.claim_grant(reference['id'])
        actual=self.run_store([dict(op='grant',owner=c['id'])])[0]['ok']
        self.compare_character(actual,c)
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        self.assertEqual(self.run_store([dict(op='grant',owner=c['id'])])[0]['ok'],actual)
        potion=next(i for i in c['items'] if i['definition_id']==191)
        for source,destination in [((0,1),(2,20)),((2,20),(2,20)),((2,20),(0,41))]:
            request=dict(op='move',owner=c['id'],revision=c['revision'],wire_id=potion['wire_id'],source=source,destination=destination)
            c=oracle.move_item(c['id'],c['revision'],potion['wire_id'],source,destination)
            actual=self.run_store([request])[0]['ok']; self.compare_character(actual,c)
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        for remaining in (4,3,2,1,0):
            c['hp']=1; request=dict(op='save',character=copy.deepcopy(c)); oracle.save(c)
            self.compare_character(self.run_store([request])[0]['ok'],c)
            request=dict(op='potion',owner=c['id'],revision=c['revision'],wire_id=potion['wire_id'])
            c,left=oracle.consume_potion(c['id'],c['revision'],potion['wire_id'])
            actual=self.run_store([request])[0]['ok']
            self.assertEqual(actual[1],remaining); self.assertEqual(left,remaining)
            self.compare_character(actual[0],c)
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        request=dict(op='heal',owner=c['id'],revision=c['revision'])
        c=oracle.heal_resources(c['id'],c['revision'])
        self.compare_character(self.run_store([request])[0]['ok'],c)
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))

    def test_inventory_sql_failure_rolls_back_allocator_location_count_and_revision(self):
        store=CharacterStore(self.path); c=store.create(0,'롤백',APPEARANCE)
        with store.connect() as db:
            db.execute("CREATE TRIGGER reject_update AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='grant',owner=c['id'])])[0])
        self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db: db.execute('DROP TRIGGER reject_update')
        c=store.claim_grant(c['id']); c['hp']=1; store.save(c)
        potion=next(i for i in c['items'] if i['definition_id']==191)
        with store.connect() as db:
            db.execute("CREATE TRIGGER reject_update AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        for request in [dict(op='move',owner=c['id'],revision=c['revision'],wire_id=potion['wire_id'],source=[0,1],destination=[2,20]),
                        dict(op='potion',owner=c['id'],revision=c['revision'],wire_id=potion['wire_id']),
                        dict(op='heal',owner=c['id'],revision=c['revision'])]:
            self.assertIn('error',self.run_store([request])[0])
            self.assertEqual(self.snapshot(self.path),before)

    def test_full_bag_pending_grant_and_shared_allocator_collision(self):
        store=CharacterStore(self.path); c=store.create(0,'가방',APPEARANCE)
        with store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,191,1,0,?,0)',
                    (110000000+slot,c['id'],slot))
            # A second table reserves the first ID; all namespaces share allocation.
            db.execute("INSERT INTO npc_instances VALUES(?,'test','K07',0,0,0,61,'test',100000000,1)",(c['id'],))
        before=self.snapshot(self.path)
        self.run_store([dict(op='grant',owner=c['id'])])
        self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db: db.execute('DELETE FROM items WHERE wire_id=110000005')
        actual=self.run_store([dict(op='grant',owner=c['id'])])[0]['ok']
        item=next(i for i in actual['items'] if i['wire_id']==100000001)
        self.assertEqual((item['slot'],item['quantity']),(5,5))
        self.assertEqual(actual['revision'],1)

    def test_inventory_rejects_foreign_stale_occupied_and_equipment_requirements(self):
        store=CharacterStore(self.path); c=store.create(0,'장비',APPEARANCE); other=store.create(1,'다른주인',APPEARANCE)
        c=store.claim_grant(c['id']); potion=next(i for i in c['items'] if i['definition_id']==191)
        requests=[dict(op='move',owner=other['id'],revision=0,wire_id=potion['wire_id'],source=[0,1],destination=[2,0]),
                  dict(op='move',owner=c['id'],revision=0,wire_id=potion['wire_id'],source=[0,1],destination=[2,0]),
                  dict(op='move',owner=c['id'],revision=c['revision'],wire_id=potion['wire_id'],source=[0,1],destination=[0,0]),
                  dict(op='move',owner=c['id'],revision=c['revision'],wire_id=potion['wire_id'],source=[0,1],destination=[2,21]),
                  dict(op='potion',owner=c['id'],revision=c['revision'],wire_id=potion['wire_id'])]
        before=self.snapshot(self.path)
        for result in self.run_store(requests): self.assertIn('error',result)
        self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute("INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(100000010,?,113,1,0,2,5,'local_quest_buckler_v1')",(c['id'],))
        c=store.get(0)
        request=dict(op='move',owner=c['id'],revision=c['revision'],wire_id=100000010,source=[0,2],destination=[1,17])
        result=self.run_store([request])[0]['ok']
        self.assertEqual(next(i for i in result['items'] if i['definition_id']==113)['container'],1)
        # Unequip then lower STR in disposable fixture: equip must now reject.
        request.update(revision=result['revision'],source=[1,17],destination=[0,2])
        result=self.run_store([request])[0]['ok']
        with store.connect() as db: db.execute('UPDATE base_stat_progress SET str_points=0 WHERE owner_id=?',(c['id'],))
        request.update(revision=result['revision'],source=[0,2],destination=[1,17])
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)

    def test_cat_lifetime_growth_clock_rollback_and_travel_match_python(self):
        oracle=CharacterStore(Path(self.temp.name)/'effects.sqlite3')
        c=oracle.create(0,'효과',APPEARANCE)
        self.path.write_bytes(oracle.path.read_bytes())
        for operation,now,force in [('cast_cat',1000,False),('expire_cat',1500,False),
                                    ('expire_cat',1200,False),('cast_cat',1600,False),
                                    ('expire_cat',31600,False),('cast_cat',32000,False)]:
            request=dict(op=operation,owner=c['id'],revision=c['revision'],now_ms=now,force=force)
            expected=(oracle.cast_cat(c['id'],c['revision'],now) if operation=='cast_cat' else
                      oracle.expire_cat(c['id'],c['revision'],now,force))
            actual=self.run_store([request])[0]['ok']; c=expected[0]
            self.compare_character(actual[0],c); self.assertEqual(actual[1:],list(expected[1:]))
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        candidate=copy.deepcopy(c); candidate.update(map='L12',x=4752,y=3136)
        request=dict(op='travel',character=candidate,now_ms=33000,force=True)
        expected=oracle.complete_travel_with_effect(candidate,33000,True)
        actual=self.run_store([request])[0]['ok']
        self.compare_character(actual[0],expected[0]); self.assertEqual(actual[1],expected[1])
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))

    def test_cat_growth_boundary_and_failed_travel_are_atomic(self):
        from arcane.skill_rules import EXPERIENCE
        oracle=CharacterStore(Path(self.temp.name)/'effect-growth.sqlite3')
        c=oracle.create(0,'성장',APPEARANCE)
        with oracle.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=? WHERE owner_id=? AND knowledge_id=14',(EXPERIENCE[2]-1,c['id']))
        self.path.write_bytes(oracle.path.read_bytes())
        request=dict(op='cast_cat',owner=c['id'],revision=c['revision'],now_ms=1000)
        expected=oracle.cast_cat(c['id'],c['revision'],1000)
        actual=self.run_store([request])[0]['ok']; self.compare_character(actual[0],expected[0])
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        # Fresh revision cannot recast an active effect; nothing changes.
        request['revision']=actual[0]['revision']
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        store=CharacterStore(self.path)
        with store.connect() as db:
            db.execute("CREATE TRIGGER reject_travel AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,'test'); END")
        candidate=actual[0]; candidate.update(map='L12',x=4700,y=3100)
        request=dict(op='travel',character=candidate,now_ms=32000,force=False)
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)

    def economy_fixture(self,meat=0,gold=0):
        store=CharacterStore(self.path)
        c=store.create(0,'경제검사',APPEARANCE)
        npcs=store.ensure_npcs(c['id'],'K07')+store.ensure_npcs(c['id'],'L12')
        with store.connect() as db:
            db.execute('UPDATE characters SET gold=? WHERE id=?',(gold,c['id']))
            for index in range(meat):
                container,slot=[(0,21),(2,5),(0,3),(2,0)][index]
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,?,?,0)',
                           (110000000+index,c['id'],container,slot))
        return store,store.get(0),{n['npc_key']:n for n in npcs}

    def economy_oracle(self):
        path=Path(self.temp.name)/'economy-oracle.sqlite3'
        path.write_bytes(self.path.read_bytes())
        return CharacterStore(path)

    @staticmethod
    def python_trade(store,op,trade):
        args=copy.deepcopy(trade); args['owner_id']=args.pop('owner')
        return getattr(store,'buy_potion' if op=='buy' else 'sell_item')(**args)

    def test_npc_sets_allocator_idempotence_and_corrupt_placement_refusal(self):
        store=CharacterStore(self.path); c=store.create(0,'배치',APPEARANCE)
        oracle=self.economy_oracle()
        for map_id in ('K07','L12','A14','K07'):
            expected=oracle.ensure_npcs(c['id'],map_id)
            actual=self.run_store([dict(op='npcs',owner=c['id'],map=map_id)])[0]['ok']
            self.assertEqual(actual,expected)
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='npcs',owner=999,map='K07')])[0])
        self.assertEqual(self.snapshot(self.path),before)
        # Partial sets and a mismatched map/key are refused without repair.
        for sql,map_id in [("DELETE FROM npc_instances WHERE npc_key='K07/general_store'",'K07'),
                           ("UPDATE npc_instances SET map='A14' WHERE npc_key='L12/jamie'",'L12')]:
            with store.connect() as db: db.execute(sql)
            before=self.snapshot(self.path)
            self.assertIn('error',self.run_store([dict(op='npcs',owner=c['id'],map=map_id)])[0])
            with self.assertRaises(SaveError): store.ensure_npcs(c['id'],map_id)
            self.assertEqual(self.snapshot(self.path),before)
        # Roll back all insertions, including the shared allocator, on late failure.
        with store.connect() as db:
            db.execute('DELETE FROM npc_instances')
            db.execute("CREATE TRIGGER reject_npc AFTER INSERT ON npc_instances WHEN NEW.npc_key='K07/food' BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='npcs',owner=c['id'],map='K07')])[0])
        self.assertEqual(self.snapshot(self.path),before)
        from arcane.character_store import LEGACY_NPC_CONFIG
        with store.connect() as db:
            db.execute('DROP TRIGGER reject_npc')
            for index,(key,map_id,definition,x,y,z,name) in enumerate(LEGACY_NPC_CONFIG):
                db.execute('INSERT INTO npc_instances VALUES(?,?,?,?,?,?,?,?,?,1)',
                           (c['id'],key,map_id,x,y,z,definition,name,100100000+index))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='npcs',owner=c['id'],map='K07')])[0])
        self.assertEqual(self.snapshot(self.path),before)

    def test_quest_material_order_reward_and_equipment_match_python(self):
        store,c,npcs=self.economy_fixture(meat=4)
        with store.connect() as db:
            db.execute("INSERT INTO kill_claims VALUES(?,'pendingtest',1,100000099,1000,0,135,1,'pending',NULL)",(c['id'],))
        oracle=self.economy_oracle(); npc=npcs['K07/instructor']['wire_id']
        request=dict(op='accept_quest',owner=c['id'],revision=c['revision'],npc_wire_id=npc)
        expected=oracle.accept_quest(c['id'],c['revision'],npc)
        actual=self.run_store([request])[0]['ok']; c=expected[0]
        self.compare_character(actual[0],c); self.assertTrue(actual[1])
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        # A stale retry rejects, a current retry returns the existing quest.
        self.assertIn('error',self.run_store([request])[0])
        request['revision']=c['revision']
        actual=self.run_store([request])[0]['ok']; self.assertFalse(actual[1]); self.compare_character(actual[0],c)
        status=self.run_store([dict(op='quest_status',owner=c['id'])])[0]['ok']
        self.assertEqual(status[1:],[4,1]); self.assertEqual(status[0]['state'],'active')
        request['op']='turnin_quest'
        expected=oracle.turnin_quest(c['id'],c['revision'],npc)
        actual=self.run_store([request])[0]['ok']; c=expected[0]
        self.compare_character(actual[0],c); self.assertEqual(actual[1],expected[1])
        self.assertEqual(actual[1],[110000002,110000000,110000003])
        self.assertEqual(c['gold'],750)
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        status=self.run_store([dict(op='quest_status',owner=c['id'])])[0]['ok']
        receipt=status[0]['completion_receipt']
        self.assertRegex(receipt,r'^[0-9a-f]{24}$'); self.assertIsNotNone(status[0]['completed_at'])
        request['revision']=c['revision']
        self.assertIn('error',self.run_store([request])[0])
        self.assertEqual(store.quest_status(c['id'])[0]['completion_receipt'],receipt)
        for definition,equip_slot,grant in [(113,17,'local_quest_buckler_v1'),(50,16,'local_quest_dagger_v1')]:
            request=dict(op='claim_equipment',owner=c['id'],revision=c['revision'],npc_wire_id=npc,definition=definition)
            expected=oracle._claim_equipment(c['id'],c['revision'],npc,definition)
            actual=self.run_store([request])[0]['ok']; c=expected[0]; item=actual[1]
            self.compare_character(actual[0],c)
            self.assertEqual(item,{k:expected[1][k] for k in item})
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
            self.assertTrue(self.run_store([dict(op='reward_claimed',owner=c['id'],grant=grant)])[0]['ok'])
            request['revision']=c['revision']
            self.assertIn('error',self.run_store([request])[0])
            source=[item['container'],item['slot']]; destination=[1,equip_slot]
            request=dict(op='move',owner=c['id'],revision=c['revision'],wire_id=item['wire_id'],source=source,destination=destination)
            c=oracle.move_item(c['id'],c['revision'],item['wire_id'],tuple(source),tuple(destination))
            self.compare_character(self.run_store([request])[0]['ok'],c)
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))

    def test_quest_distance_owner_material_gold_and_atomic_failures(self):
        store,c,npcs=self.economy_fixture(meat=3)
        npc=npcs['K07/instructor']['wire_id']
        other=store.create(1,'다른용사',APPEARANCE)
        request=dict(op='accept_quest',owner=c['id'],revision=c['revision'],npc_wire_id=npc)
        for patch in [dict(owner=other['id']),dict(npc_wire_id=npcs['K07/food']['wire_id']),dict(revision=99)]:
            before=self.snapshot(self.path)
            self.assertIn('error',self.run_store([dict(request,**patch)])[0]); self.assertEqual(self.snapshot(self.path),before)
        # Exact radius is accepted, one unit beyond is rejected (Z is ignored in v21).
        with store.connect() as db: db.execute('UPDATE characters SET x=4369,y=3696 WHERE id=?',(c['id'],))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db: db.execute('UPDATE characters SET x=4368,z=50 WHERE id=?',(c['id'],))
        c=self.run_store([request])[0]['ok'][0]
        request.update(op='turnin_quest',revision=c['revision'])
        with store.connect() as db:
            db.execute('UPDATE characters SET gold=2147483000 WHERE id=?',(c['id'],))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('UPDATE characters SET gold=0 WHERE id=?',(c['id'],))
            db.execute("CREATE TRIGGER reject_quest AFTER UPDATE ON quest_progress BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('DROP TRIGGER reject_quest')
            db.execute('DELETE FROM items WHERE wire_id=110000001')
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)

    def test_equipment_full_bag_and_late_sql_failure_preserve_reward(self):
        store,c,npcs=self.economy_fixture(meat=3)
        npc=npcs['K07/instructor']['wire_id']
        c,_=store.accept_quest(c['id'],c['revision'],npc)
        c,_=store.turnin_quest(c['id'],c['revision'],npc)
        with store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,191,1,0,?,0)',(110000100+slot,c['id'],slot))
        request=dict(op='claim_equipment',owner=c['id'],revision=c['revision'],npc_wire_id=npc,definition=113)
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('DELETE FROM items WHERE wire_id=110000101')
            db.execute("CREATE TRIGGER reject_reward AFTER INSERT ON inventory_grants BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db: db.execute('DROP TRIGGER reject_reward')
        result=self.run_store([request])[0]['ok']
        self.assertEqual(result[1]['slot'],1)

    def test_kelly_jamie_purchase_refill_sale_and_receipts_match_python(self):
        store,c,npcs=self.economy_fixture(gold=1000)
        oracle=self.economy_oracle()
        for key in ('K07/pharmacist','L12/jamie'):
            npc=npcs[key]; c.update(map=npc['map'],x=npc['x'],y=npc['y'])
            request=dict(op='save',character=copy.deepcopy(c)); oracle.save(c)
            self.compare_character(self.run_store([request])[0]['ok'],c)
            stock=oracle.reserve_stock_id(c['id'],c['revision'])
            self.assertEqual(self.run_store([dict(op='stock',owner=c['id'],revision=c['revision'])])[0]['ok'],stock)
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
            target=None
            for count in (2,3):
                trade=dict(owner=c['id'],revision=c['revision'],request_key=key.split('/')[-1]+str(count),quantity=count,
                           target_wire_id=target,stock_wire_id=stock,npc_wire_id=npc['wire_id'],npc_key=key)
                expected=self.python_trade(oracle,'buy',trade)
                actual=self.run_store([dict(op='buy',trade=trade)])[0]['ok']; c=expected[0]
                self.compare_character(actual[0],c); self.assertEqual(actual[1:],list(expected[1:]))
                target=actual[1]['wire_id']
                self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
                receipt=self.run_store([dict(op='receipt',owner=c['id'],request_key=trade['request_key'])])[0]['ok']
                self.assertEqual({k:v for k,v in receipt.items() if k!='created_at'},
                                 {k:v for k,v in oracle.trade_receipt(c['id'],trade['request_key']).items() if k!='created_at'})
                # Restarted process, stale revision: receipt resolves a lost reply.
                repeat=self.run_store([dict(op='buy',trade=trade)])[0]['ok']
                self.assertEqual(repeat[1:],[None,True]); self.compare_character(repeat[0],c)
                # A partial stack must be the quoted one; no second stack may
                # be created to bypass its capacity, including in quick slots.
                changes=[dict(quantity=4 if count==2 else 1,target_wire_id=target)]
                if count==2: changes.append(dict(quantity=1,target_wire_id=target+1))
                for change in changes:
                    bad=dict(trade,**change,revision=c['revision'],request_key='invalidquote')
                    before=self.snapshot(self.path)
                    with self.assertRaises(SaveError): self.python_trade(oracle,'buy',bad)
                    self.assertIn('error',self.run_store([dict(op='buy',trade=bad)])[0])
                    self.assertEqual(self.snapshot(self.path),before)
                if count==2:
                    move=dict(op='move',owner=c['id'],revision=c['revision'],wire_id=target,source=[0,1],destination=[2,20])
                    c=oracle.move_item(c['id'],c['revision'],target,(0,1),(2,20))
                    self.compare_character(self.run_store([move])[0]['ok'],c)
            # Jamie buys nothing. Sell the complete stack to Kelly after travel.
            kelly=npcs['K07/pharmacist']; c.update(map='K07',x=kelly['x'],y=kelly['y'])
            request=dict(op='save',character=copy.deepcopy(c)); oracle.save(c); self.run_store([request])
            sale=dict(owner=c['id'],revision=c['revision'],request_key=key.split('/')[-1]+'sale',npc_key='K07/pharmacist',
                      wire_id=target,expected_quantity=5,npc_wire_id=kelly['wire_id'],native_slot=None)
            expected=self.python_trade(oracle,'sell',sale)
            actual=self.run_store([dict(op='sell',trade=sale)])[0]['ok']; c=expected[0]
            self.compare_character(actual[0],c); self.assertEqual(actual[1:],list(expected[1:]))
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
            repeat=self.run_store([dict(op='buy',trade=trade),dict(op='sell',trade=sale)])
            for response in repeat: self.assertEqual(response['ok'][1:],[None,True])

    def test_native_olga_sale_slot_and_identity_match_python(self):
        store,c,npcs=self.economy_fixture(meat=4)
        npc=npcs['K07/food']; c.update(x=npc['x'],y=npc['y']); store.save(c)
        oracle=self.economy_oracle()
        trade=dict(owner=c['id'],revision=c['revision'],request_key='닭고기판매１２',npc_key='K07/food',wire_id=110000000,
                   expected_quantity=1,npc_wire_id=npc['wire_id'],native_slot=21)
        for change in (dict(native_slot=3),dict(native_slot=42),dict(expected_quantity=2),dict(wire_id=110000001,native_slot=5),
                       dict(npc_key='L12/jamie',npc_wire_id=npcs['L12/jamie']['wire_id'])):
            bad=dict(trade,**change); before=self.snapshot(self.path)
            with self.assertRaises(SaveError): self.python_trade(oracle,'sell',bad)
            self.assertIn('error',self.run_store([dict(op='sell',trade=bad)])[0]); self.assertEqual(self.snapshot(self.path),before)
        expected=self.python_trade(oracle,'sell',trade)
        actual=self.run_store([dict(op='sell',trade=trade)])[0]['ok']
        self.compare_character(actual[0],expected[0]); self.assertEqual(actual[1:],list(expected[1:]))
        self.assertEqual(actual[0]['gold'],8)
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        retry=self.run_store([dict(op='sell',trade=trade)])[0]['ok']
        self.assertEqual(retry[1:],[None,True])

    def test_buy_validation_full_bag_balance_and_failed_receipt_are_atomic(self):
        store,c,npcs=self.economy_fixture(gold=1000)
        npc=npcs['K07/pharmacist']; c.update(x=npc['x'],y=npc['y']); store.save(c)
        trade=dict(owner=c['id'],revision=c['revision'],request_key='purchase',quantity=2,target_wire_id=None,
                   stock_wire_id=150000000,npc_wire_id=npc['wire_id'],npc_key=npc['npc_key'])
        oracle=self.economy_oracle()
        for change in (dict(request_key=''),dict(request_key='a'*33),dict(request_key='a-b'),dict(quantity=0),dict(quantity=6),
                       dict(target_wire_id=99),dict(npc_key='K07/general_store'),dict(npc_wire_id=99),dict(revision=0),dict(owner=999)):
            bad=dict(trade,**change); before=self.snapshot(self.path)
            with self.assertRaises(SaveError): self.python_trade(oracle,'buy',bad)
            self.assertIn('error',self.run_store([dict(op='buy',trade=bad)])[0]); self.assertEqual(self.snapshot(self.path),before)
        # Failure at the last receipt statement must undo item, gold and allocation.
        with store.connect() as db:
            db.execute("CREATE TRIGGER reject_receipt AFTER INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='buy',trade=trade)])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('DROP TRIGGER reject_receipt')
            db.execute('UPDATE characters SET gold=49 WHERE id=?',(c['id'],))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='buy',trade=trade)])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('UPDATE characters SET gold=1000 WHERE id=?',(c['id'],))
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,135,1,0,?,0)',(110000100+slot,c['id'],slot))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='buy',trade=trade)])[0]); self.assertEqual(self.snapshot(self.path),before)

    def test_foreign_trade_key_collision_and_sale_failure_rollback(self):
        store,c,npcs=self.economy_fixture(meat=1,gold=1000)
        other=store.create(1,'영수증주인',APPEARANCE)
        npc=npcs['K07/food']; c.update(x=npc['x'],y=npc['y']); store.save(c)
        sale=dict(owner=c['id'],revision=c['revision'],request_key='samekey',npc_key=npc['npc_key'],wire_id=110000000,
                  expected_quantity=1,npc_wire_id=npc['wire_id'],native_slot=21)
        with store.connect() as db:
            db.execute("INSERT INTO trade_receipts(request_key,owner_id,npc_key,verb,definition_id,quantity,unit_price,gold_delta,input_item_ids,output_item_ids) VALUES('samekey',?,'K07/food','sell',135,1,8,8,'[]','[]')",(other['id'],))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='sell',trade=sale)])[0]); self.assertEqual(self.snapshot(self.path),before)
        self.assertIsNone(self.run_store([dict(op='receipt',owner=c['id'],request_key='samekey')])[0]['ok'])
        with store.connect() as db:
            db.execute('DELETE FROM trade_receipts')
            db.execute('UPDATE characters SET gold=2147483640 WHERE id=?',(c['id'],))
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='sell',trade=sale)])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('UPDATE characters SET gold=1000 WHERE id=?',(c['id'],))
            db.execute("CREATE TRIGGER reject_receipt AFTER INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='sell',trade=sale)])[0]); self.assertEqual(self.snapshot(self.path),before)

    def test_trade_request_keys_use_python_unicode_letter_number_categories(self):
        store,c,npcs=self.economy_fixture(gold=1000)
        npc=npcs['K07/pharmacist']; c.update(x=npc['x'],y=npc['y']); store.save(c)
        oracle=self.economy_oracle()
        # Other_Alphabetic combining marks are accepted by Rust's standard
        # predicate but are rejected by Python's letter/number categories.
        for key in ('a\u0345','a\u05b0','a\u1885','a\u093e','a_b','가'*33,'\U00011f02','Ⅳ²１２','가'*32,'a'*32):
            potion=next((i for i in c['items'] if i['definition_id']==191),None)
            trade=dict(owner=c['id'],revision=c['revision'],request_key=key,quantity=1,
                       target_wire_id=potion['wire_id'] if potion else None,stock_wire_id=150000000,
                       npc_wire_id=npc['wire_id'],npc_key=npc['npc_key'])
            before=self.snapshot(self.path)
            if key.isalnum() and len(key)<=32:
                expected=self.python_trade(oracle,'buy',trade)
                actual=self.run_store([dict(op='buy',trade=trade)])[0]['ok']; c=expected[0]
                self.compare_character(actual[0],c); self.assertEqual(actual[1:],list(expected[1:]))
                self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
            else:
                with self.assertRaises(SaveError): self.python_trade(oracle,'buy',trade)
                self.assertIn('error',self.run_store([dict(op='buy',trade=trade)])[0]); self.assertEqual(self.snapshot(self.path),before)


    def combat_fixture(self,map_id='K07',armed=False,shield=False,cat=False):
        store=CharacterStore(self.path)
        c=store.create(0,'전투검사',APPEARANCE)
        if armed or shield:
            npc=next(n for n in store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/instructor')
            with store.connect() as db:
                db.execute("INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?,'local_chickenmeat_v1','completed')",(c['id'],))
            for definition,enabled,slot in ((50,armed,16),(113,shield,17)):
                if enabled:
                    c,item=store._claim_equipment(c['id'],c['revision'],npc['wire_id'],definition)
                    c=store.move_item(c['id'],c['revision'],item['wire_id'],(0,item['slot']),(1,slot))
        if cat: c,_,_=store.cast_cat(c['id'],c['revision'],1000)
        targets=store.ensure_encounters(c['id'],map_id)
        if map_id=='L12':
            c.update(map='L12',x=targets[0]['x'],y=targets[0]['y']); store.save(c)
        return store,c,targets

    def attack_pair(self,oracle,c,target,now):
        request=dict(op='attack',owner=c['id'],revision=c['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=now)
        expected=oracle.resolve_attack(c['id'],c['revision'],target['wire_id'],target['revision'],now)
        actual=self.run_store([request])[0]['ok']
        self.compare_character(actual[0],expected[0]); self.assertEqual(actual[1:],list(expected[1:]))
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        return expected

    def test_encounter_initialization_region_persistence_and_atomic_allocation(self):
        store=CharacterStore(self.path); c=store.create(0,'사냥터',APPEARANCE)
        oracle=self.economy_oracle()
        for map_id in ('K07','L12','A14','K07','L12'):
            expected=oracle.ensure_encounters(c['id'],map_id)
            actual=self.run_store([dict(op='ensure_encounters',owner=c['id'],map=map_id)])[0]['ok']
            self.assertEqual(actual,expected); self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        with store.connect() as db:
            db.execute("DELETE FROM encounters WHERE spawn_key='L12/rat/01'")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='ensure_encounters',owner=c['id'],map='L12')])[0])
        self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('DELETE FROM encounters')
            db.execute("CREATE TRIGGER reject_spawn AFTER INSERT ON encounters WHEN NEW.spawn_key='K07/rat/01' BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([dict(op='ensure_encounters',owner=c['id'],map='K07')])[0])
        self.assertEqual(self.snapshot(self.path),before)

    def test_hunt_kill_respawn_retained_corpse_and_manual_loot_match_python(self):
        store,c,targets=self.combat_fixture()
        oracle=self.economy_oracle(); now=2000
        for index,target in enumerate(targets):
            while target['state']=='alive':
                c,target,_,_,_=self.attack_pair(oracle,c,target,now); now+=1000
            old_id=target['wire_id']; due=target['respawn_due_epoch_ms']
            request=dict(op='respawn',owner=c['id'],spawn_key=target['spawn_key'],generation=target['generation'],due_ms=due,epoch_ms=due)
            before=self.snapshot(self.path)
            for change in (dict(epoch_ms=due-1),dict(generation=target['generation']+1),dict(due_ms=due+1)):
                self.assertIn('error',self.run_store([dict(request,**change)])[0])
                self.assertEqual(self.snapshot(self.path),before)
            expected=oracle.respawn_encounter(c['id'],target['spawn_key'],target['generation'],due,due)
            actual=self.run_store([request])[0]['ok']; self.assertEqual(actual,expected)
            self.assertNotEqual(actual['wire_id'],old_id); self.assertEqual(actual['generation'],2)
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
            # The same timer cannot spawn twice; an old creature ID cannot be hit.
            before=self.snapshot(self.path)
            for result in self.run_store([request,dict(op='attack',owner=c['id'],revision=c['revision'],target_id=old_id,target_revision=target['revision'],epoch_ms=due)]):
                self.assertIn('error',result)
            self.assertEqual(self.snapshot(self.path),before)
            pending=self.run_store([dict(op='pending_loot',owner=c['id'],revision=c['revision'],max_items=20)])[0]['ok']
            self.compare_character(pending[0],c); self.assertEqual(pending[1],[])
            death_time=now-1000
            corpse=oracle.inspect_corpse(c['id'],c['revision'],old_id,death_time)
            self.assertEqual(self.run_store([dict(op='inspect_corpse',owner=c['id'],revision=c['revision'],corpse_id=old_id,epoch_ms=death_time)])[0]['ok'],corpse)
            self.assertEqual(self.run_store([dict(op='corpse_item',owner=c['id'],revision=c['revision'],corpse_id=old_id,epoch_ms=death_time)])[0]['ok'],oracle.corpse_item(corpse))
            if target['definition_id']==205:
                # Unclaimed meat stays available long after both timers.
                now=death_time+600000
                request=dict(op='corpses',owner=c['id'],map='K07',epoch_ms=now)
                self.assertEqual(self.run_store([request])[0]['ok'],oracle.load_corpses(c['id'],'K07',now))
                self.assertIn(old_id,[r['wire_id'] for r in self.run_store([request])[0]['ok']])
                destination,slot=(0,0) if index==0 else (2,20)
                loot=dict(owner=c['id'],revision=c['revision'],corpse_id=old_id,wire_id=corpse['loot_wire_id'],destination=destination,slot=slot,epoch_ms=now)
                c=oracle.take_corpse_item(c['id'],c['revision'],old_id,corpse['loot_wire_id'],destination,slot,now)
                self.compare_character(self.run_store([dict(op='take_loot',loot=loot)])[0]['ok'],c)
                self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
                self.assertEqual(next(i for i in c['items'] if i['wire_id']==corpse['loot_wire_id'])['container'],destination)
                before=self.snapshot(self.path); loot['revision']=c['revision']
                self.assertIn('error',self.run_store([dict(op='take_loot',loot=loot)])[0]); self.assertEqual(self.snapshot(self.path),before)
            else: now=death_time
            for when,visible in ((now+29999,True),(now+30000,False)):
                actual=self.run_store([dict(op='corpses',owner=c['id'],map='K07',epoch_ms=when)])[0]['ok']
                self.assertEqual(actual,oracle.load_corpses(c['id'],'K07',when))
                self.assertEqual(old_id in [r['wire_id'] for r in actual],visible)
        self.assertEqual(c['kills'],3); self.assertEqual(c['experience'],30)
        self.assertEqual(sum(i['definition_id']==135 for i in c['items']),2)

    def test_l12_defeat_rescue_and_map_revisit_keep_target_damage(self):
        store,c,targets=self.combat_fixture('L12')
        c.update(hp=1,battle_mode=1); store.save(c)
        oracle=self.economy_oracle()
        c,target,_,_,collapsed=self.attack_pair(oracle,c,targets[0],2000)
        self.assertTrue(collapsed); self.assertEqual((c['map'],c['x'],c['y'],c['z'],c['battle_mode']),('K07',4208,3696,0,0))
        self.assertEqual(c['hp'],max(30,c['base_levels'][3]*4)//2)
        for map_id in ('K07','L12','K07','L12'):
            expected=oracle.ensure_encounters(c['id'],map_id)
            actual=self.run_store([dict(op='ensure_encounters',owner=c['id'],map=map_id)])[0]['ok']
            self.assertEqual(actual,expected); self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        self.assertEqual(oracle.load_encounters(c['id'],'L12')[0]['hp'],target['hp'])
        c.update(map='L12',x=target['x'],y=target['y']); request=dict(op='save',character=copy.deepcopy(c)); oracle.save(c)
        self.compare_character(self.run_store([request])[0]['ok'],c)
        while target['state']=='alive': c,target,_,_,_=self.attack_pair(oracle,c,target,3000)
        self.assertEqual(c['map'],'L12'); self.assertEqual(c['kills'],1)

    def test_dagger_growth_caps_resource_normalization_and_guard_match_python(self):
        from arcane.skill_rules import POINTS,EXPERIENCE,maximum_mp
        store,c,targets=self.combat_fixture(armed=True,shield=True,cat=True)
        baseline=self.path.read_bytes()
        cases=[(0,160,None),(0,EXPERIENCE[50]-1,None),(0,EXPERIENCE[50]+1,None),
               (3,EXPERIENCE[100]-1,None),(3,EXPERIENCE[100],None),
               (0,160,[POINTS[50+1]-1,POINTS[100],POINTS[100],POINTS[100]]),
               (0,160,[POINTS[83+1]-1,POINTS[90],POINTS[87],POINTS[90]])]
        for race,xp,points in cases:
            with self.subTest(race=race,xp=xp,points=points):
                self.path.write_bytes(baseline)
                appearance=list(APPEARANCE); appearance[10]=race
                with store.connect() as db:
                    db.execute('UPDATE characters SET appearance=? WHERE id=?',(json.dumps(appearance),c['id']))
                    db.execute('UPDATE knowledge_progress SET experience=? WHERE owner_id=? AND knowledge_id=18',(xp,c['id']))
                    if points:
                        db.execute('UPDATE base_stat_progress SET str_points=?,dex_points=?,int_points=?,sta_points=? WHERE owner_id=?',(*points,c['id']))
                        db.execute('UPDATE characters SET hp=?,mp=? WHERE id=?',(400,maximum_mp(points,race),c['id']))
                current=store.get(0); oracle=self.economy_oracle()
                after,target,damage,_,_=self.attack_pair(oracle,current,targets[0],2000)
                self.assertEqual(target['counter_damage'],1); self.assertGreater(damage,0)
                self.assertLessEqual(after['mp'],after['max_mp']); self.assertLessEqual(after['hp'],max(30,after['base_levels'][3]*4))
        # Cat is active only for valid time ordering; stale active rows are not
        # silently expired by this transaction (the world tick owns expiration).
        for when,counter in ((999,2),(1000,1),(30999,1),(31000,2)):
            self.path.write_bytes(baseline); oracle=self.economy_oracle()
            _,target,_,_,_=self.attack_pair(oracle,store.get(0),targets[0],when)
            self.assertEqual(target['counter_damage'],counter)
        self.path.write_bytes(baseline)
        with store.connect() as db: db.execute('UPDATE ability_effects SET last_seen_epoch_ms=5000')
        oracle=self.economy_oracle()
        _,target,_,_,_=self.attack_pair(oracle,store.get(0),targets[0],4000)
        self.assertEqual(target['counter_damage'],2)

    def test_attack_rejects_stale_foreign_distance_map_and_invalid_dagger(self):
        from arcane.skill_rules import POINTS,EXPERIENCE
        store,c,targets=self.combat_fixture(armed=True)
        other=store.create(1,'다른전사',APPEARANCE); target=targets[0]
        request=dict(op='attack',owner=c['id'],revision=c['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=2000)
        for change in (dict(revision=0),dict(target_revision=99),dict(target_id=999),dict(owner=other['id'],revision=0)):
            before=self.snapshot(self.path)
            self.assertIn('error',self.run_store([dict(request,**change)])[0]); self.assertEqual(self.snapshot(self.path),before)
        baseline=self.path.read_bytes()
        for sql,args in [('UPDATE characters SET x=? WHERE id=?',(target['x']+193,c['id'])),
                         ('UPDATE characters SET map=? WHERE id=?',('L12',c['id'])),
                         ('UPDATE base_stat_progress SET str_points=? WHERE owner_id=?',(POINTS[9],c['id'])),
                         ('UPDATE knowledge_progress SET experience=? WHERE owner_id=? AND knowledge_id=18',(99,c['id'])),
                         ('UPDATE knowledge_progress SET experience=? WHERE owner_id=? AND knowledge_id=18',(EXPERIENCE[51],c['id']))]:
            self.path.write_bytes(baseline)
            with store.connect() as db: db.execute(sql,args)
            oracle=self.economy_oracle(); before=self.snapshot(self.path)
            with self.assertRaises(SaveError): oracle.resolve_attack(c['id'],c['revision'],target['wire_id'],target['revision'],2000)
            self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        self.path.write_bytes(baseline)
        with store.connect() as db: db.execute('UPDATE characters SET x=?,y=?,z=100 WHERE id=?',(target['x']+192,target['y'],c['id']))
        oracle=self.economy_oracle()
        self.attack_pair(oracle,store.get(0),target,2000)

    def test_attack_failure_rolls_back_growth_kill_loot_allocator_and_rescue(self):
        store,c,targets=self.combat_fixture(armed=True)
        target=targets[0]
        baseline=self.path.read_bytes()
        triggers=['AFTER UPDATE ON knowledge_progress','AFTER UPDATE ON base_stat_progress','AFTER UPDATE ON encounters',
                  'AFTER UPDATE ON characters','AFTER INSERT ON kill_claims','AFTER UPDATE ON item_allocator','AFTER INSERT ON corpses']
        for lethal in (False,True):
            for trigger in triggers[:4] if not lethal else triggers:
                with self.subTest(lethal=lethal,trigger=trigger):
                    self.path.write_bytes(baseline)
                    with store.connect() as db:
                        db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
                        db.execute('UPDATE encounters SET hp=? WHERE wire_id=?',(1 if lethal else 40,target['wire_id']))
                        if not lethal: db.execute('UPDATE characters SET hp=1 WHERE id=?',(c['id'],))
                        db.execute(f"CREATE TRIGGER reject_hit {trigger} BEGIN SELECT RAISE(ABORT,'test'); END")
                    before=self.snapshot(self.path)
                    request=dict(op='attack',owner=c['id'],revision=c['revision'],target_id=target['wire_id'],target_revision=target['revision'],epoch_ms=2000)
                    self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        self.path.write_bytes(baseline)
        with store.connect() as db:
            db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target['wire_id'],))
            db.execute('UPDATE item_allocator SET next_item_id=2147483647')
        before=self.snapshot(self.path)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)

    def corpse_fixture(self):
        store,c,targets=self.combat_fixture()
        target=targets[0]
        with store.connect() as db: db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target['wire_id'],))
        c,target,_,_,_=store.resolve_attack(c['id'],c['revision'],target['wire_id'],target['revision'],2000)
        corpse=store.inspect_corpse(c['id'],c['revision'],target['wire_id'],2000)
        return store,c,corpse

    def test_manual_loot_owner_distance_height_capacity_and_failure_rollback(self):
        store,c,corpse=self.corpse_fixture()
        other=store.create(1,'다른회수자',APPEARANCE)
        loot=dict(owner=c['id'],revision=c['revision'],corpse_id=corpse['wire_id'],wire_id=corpse['loot_wire_id'],destination=0,slot=0,epoch_ms=100000)
        for change in (dict(owner=other['id'],revision=0),dict(revision=0),dict(wire_id=corpse['loot_wire_id']+1),dict(destination=1),dict(slot=1),dict(destination=2,slot=21)):
            before=self.snapshot(self.path)
            self.assertIn('error',self.run_store([dict(op='take_loot',loot=dict(loot,**change))])[0]); self.assertEqual(self.snapshot(self.path),before)
        baseline=self.path.read_bytes()
        for sql,args in [('UPDATE characters SET x=? WHERE id=?',(corpse['x']+193,c['id'])),
                         ('UPDATE characters SET z=33 WHERE id=?',(c['id'],)),
                         ('UPDATE characters SET map=? WHERE id=?',('L12',c['id']))]:
            self.path.write_bytes(baseline)
            with store.connect() as db: db.execute(sql,args)
            before=self.snapshot(self.path)
            self.assertIn('error',self.run_store([dict(op='take_loot',loot=loot)])[0]); self.assertEqual(self.snapshot(self.path),before)
        for trigger in ('AFTER INSERT ON items','AFTER UPDATE ON kill_claims','AFTER UPDATE ON corpses','AFTER UPDATE ON characters'):
            self.path.write_bytes(baseline)
            with store.connect() as db: db.execute(f"CREATE TRIGGER reject_loot {trigger} BEGIN SELECT RAISE(ABORT,'test'); END")
            before=self.snapshot(self.path)
            self.assertIn('error',self.run_store([dict(op='take_loot',loot=loot)])[0]); self.assertEqual(self.snapshot(self.path),before)
        self.path.write_bytes(baseline)
        with store.connect() as db:
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,?,135,1,0,?)',(110000100+slot,c['id'],slot))
            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(110000200,?,135,1,2,20)',(c['id'],))
        before=self.snapshot(self.path)
        for destination,slot in ((0,0),(2,20)):
            self.assertIn('error',self.run_store([dict(op='take_loot',loot=dict(loot,destination=destination,slot=slot))])[0])
            self.assertEqual(self.snapshot(self.path),before)
        # Full bag still permits a free quick slot, at both distance boundaries.
        with store.connect() as db:
            db.execute('UPDATE characters SET x=?,y=?,z=32 WHERE id=?',(corpse['x']+192,corpse['y'],c['id']))
        oracle=self.economy_oracle(); loot.update(destination=2,slot=19)
        expected=oracle.take_corpse_item(c['id'],c['revision'],corpse['wire_id'],corpse['loot_wire_id'],2,19,100000)
        self.compare_character(self.run_store([dict(op='take_loot',loot=loot)])[0]['ok'],expected)
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))

    def test_legacy_pending_loot_skips_corpses_preserves_order_and_one_revision(self):
        store,c,corpse=self.corpse_fixture()
        with store.connect() as db:
            for key,when in (('legacyZ',100),('legacyB',99),('legacyA',99)):
                db.execute("INSERT INTO kill_claims VALUES(?,?,1,150000000,?,10,135,1,'pending',NULL)",(c['id'],key,when))
        oracle=self.economy_oracle()
        for limit in (0,2,3,3):
            request=dict(op='pending_loot',owner=c['id'],revision=c['revision'],max_items=limit)
            expected=oracle.materialize_pending_loot(c['id'],c['revision'],limit)
            actual=self.run_store([request])[0]['ok']; c=expected[0]
            self.compare_character(actual[0],c); self.assertEqual(actual[1],expected[1])
            self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))
        self.assertEqual(c['revision'],3) # one kill and two batches, not one bump per item
        self.assertEqual([i['origin_key'] for i in c['items'] if i['definition_id']==135],['kill:legacyA:1','kill:legacyB:1','kill:legacyZ:1'])
        self.assertEqual(store.inspect_corpse(c['id'],c['revision'],corpse['wire_id'],100000)['loot_state'],'pending')

    def test_respawn_and_legacy_loot_sql_failures_rollback_ids_and_generations(self):
        store,c,corpse=self.corpse_fixture(); baseline=self.path.read_bytes()
        respawn=dict(op='respawn',owner=c['id'],spawn_key=corpse['spawn_key'],generation=1,due_ms=10000,epoch_ms=10000)
        for trigger in ('AFTER UPDATE ON item_allocator','AFTER UPDATE ON encounters'):
            self.path.write_bytes(baseline)
            with store.connect() as db: db.execute(f"CREATE TRIGGER reject_respawn {trigger} BEGIN SELECT RAISE(ABORT,'test'); END")
            before=self.snapshot(self.path)
            self.assertIn('error',self.run_store([respawn])[0]); self.assertEqual(self.snapshot(self.path),before)
        self.path.write_bytes(baseline)
        with store.connect() as db:
            db.execute("INSERT INTO kill_claims VALUES(?,'legacy',1,150000000,1000,10,135,1,'pending',NULL)",(c['id'],))
            db.execute("CREATE TRIGGER reject_pending AFTER UPDATE ON characters BEGIN SELECT RAISE(ABORT,'test'); END")
        before=self.snapshot(self.path)
        request=dict(op='pending_loot',owner=c['id'],revision=c['revision'],max_items=3)
        self.assertIn('error',self.run_store([request])[0]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db:
            db.execute('DROP TRIGGER reject_pending')
            for slot in range(1,42):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,?,135,1,0,?)',(110000100+slot,c['id'],slot))
        before=self.snapshot(self.path)
        self.assertEqual(self.run_store([request])[0]['ok'][1],[]); self.assertEqual(self.snapshot(self.path),before)
        with store.connect() as db: db.execute('DELETE FROM items WHERE wire_id=110000101')
        oracle=self.economy_oracle(); expected=oracle.materialize_pending_loot(c['id'],c['revision'],3)
        actual=self.run_store([request])[0]['ok']; self.compare_character(actual[0],expected[0]); self.assertEqual(actual[1],expected[1])
        self.assertEqual(self.snapshot(self.path),self.snapshot(oracle.path))


if __name__=='__main__':
    unittest.main()
