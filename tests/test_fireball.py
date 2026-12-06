"""Rust Fireball integration: native wire, staged combat and disposable saves.

No Python combat oracle exists for this new feature. Assertions cover observed
native bytes and documented local policies, including rollback and disconnect.
"""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import queue
import sqlite3
import struct
import subprocess
import tempfile
import threading
import unittest

from arcane.character_store import CharacterStore
from arcane.field_catalog import FIELD_DIR
from test_rust_store import APPEARANCE
from test_rust_world import READY, pickup, place

ROOT=Path(__file__).resolve().parents[1]


def action(target,x=4208,y=3696,extra=b''):
    return (struct.pack('<IHHB',0x231,x,y,0)+b'\x19\x04O'+bytes([2+bool(extra)])+
            b'\x07Y'+struct.pack('<H',1040)+b'\x05Y'+struct.pack('<I',target)+extra+b'\x19\0\x19')


class FireballTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary=ROOT/'arcane/rust/target/debug'/('arcane-world-check.exe' if os.name=='nt' else 'arcane-world-check')
        if not cls.binary.is_file() or not (FIELD_DIR/'K07.fld').is_file():
            raise unittest.SkipTest('build Rust and provide preserved fields')

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'spell.sqlite3'
        store=CharacterStore(self.path)
        self.character=store.claim_grant(store.create(0,'주문검사',APPEARANCE)['id'])
        store.ensure_encounters(self.character['id'],'K07')
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory=sqlite3.Row
            self.target=dict(db.execute("SELECT * FROM encounters WHERE spawn_key='K07/fowl/01'").fetchone())
        self.now=100.0

    def sql(self,statement,values=()):
        with closing(sqlite3.connect(self.path)) as db:
            result=db.execute(statement,values).fetchall();db.commit();return result

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db:
            names=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {name:db.execute('SELECT * FROM "'+name+'" ORDER BY rowid').fetchall() for name in names}

    @contextmanager
    def running(self, extra_args=()):
        p=subprocess.Popen([str(self.binary),'--save',str(self.path),'--fields',str(FIELD_DIR),*extra_args],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        lines=queue.Queue()
        thread=threading.Thread(target=lambda:[lines.put(line) for line in p.stdout],daemon=True);thread.start()
        def request(op,**args):
            epoch_ms=args.pop('epoch_ms',1000000+round((self.now-100)*1000))
            p.stdin.write(json.dumps(dict(op=op,monotonic=self.now,epoch_ms=epoch_ms,**args))+'\n');p.stdin.flush()
            result=json.loads(lines.get(timeout=10))
            if 'ok' in result:self.state=result['ok']['state']
            return result
        self.request=request
        try:
            self.assertEqual(json.loads(lines.get(timeout=10)),{'ready':True})
            self.ok('enter');self.packet(READY)
            self.now+=1.01
            yield
        finally:
            p.stdin.close()
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.kill();p.wait();self.fail('Rust world did not close')
            thread.join(timeout=5);p.stdout.close();err=p.stderr.read();p.stderr.close()
            self.assertEqual(p.returncode,0,err)

    def ok(self,op,**args):
        result=self.request(op,**args);self.assertIn('ok',result,result);return result['ok']
    def packet(self,data):return self.ok('packet',hex=data.hex())
    def cast(self):return self.packet(action(self.target['wire_id']))
    def tick(self,seconds):self.now+=seconds;return self.ok('tick')
    def launch(self):
        count=self.state['projectiles']
        self.cast();self.assertEqual(self.state['casting_target'],self.target['wire_id'])
        out=self.tick(.661);self.assertEqual(self.state['projectiles'],count+1);return out
    def hit(self):return self.tick(2)
    def target_hp(self):return self.sql('SELECT hp FROM encounters WHERE wire_id=?',(self.target['wire_id'],))[0][0]
    def mp(self):return self.sql('SELECT mp FROM characters')[0][0]

    def test_native_effect_launch_and_delayed_damage_growth(self):
        self.sql('UPDATE knowledge_progress SET experience=169 WHERE knowledge_id=3')
        with self.running():
            prior=self.state['character'];mp=prior['mp'];revision=prior['revision']
            self.cast();self.tick(.659)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.target_hp(),40)
            self.assertEqual(self.state['character']['revision'],revision)
            launched=self.tick(.002)
            self.assertEqual(self.mp(),mp-10);self.assertEqual(self.target_hp(),40)
            body=struct.pack('<III6h5I',148,self.target['wire_id'],prior['object_id'],
                self.target['x'],self.target['y'],self.target['z'],prior['x'],prior['y'],prior['z'],0,1040,0,0,0)
            event=struct.pack('<IB',prior['object_id'],24)+body
            self.assertTrue(any(event.hex() in frame for frame in launched['frames']))
            self.tick(.659);self.assertEqual(self.target_hp(),40)
            self.tick(.002)
            self.assertIn(40-self.target_hp(),range(10,19));self.assertEqual(self.state['projectiles'],0)
            self.assertEqual(self.state['character']['knowledge_xp'][3],170)
            self.assertEqual(self.state['character']['knowledge_xp'][18],100)
            self.assertEqual(self.state['character']['base_points'],[31,31,40,38])
            self.assertEqual(self.state['character']['hp'],prior['hp']-3)
            after=self.snapshot();self.tick(1);self.assertEqual(self.snapshot(),after)

    def test_duplicate_and_overlapping_projectiles_use_current_target_hp(self):
        self.sql('UPDATE encounters SET x=4496 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            mp=self.mp();start=self.now;self.cast();self.cast();self.tick(.661)
            self.cast();self.assertIsNone(self.state['casting_target']);self.assertEqual(self.mp(),mp-10)
            self.now=start+1.001;self.cast();self.tick(.661)
            self.assertEqual(self.state['projectiles'],2);self.assertEqual(self.mp(),mp-20)
            self.now=start+2.2;self.ok('tick');first=self.target_hp();self.assertIn(40-first,range(10,19))
            self.now=start+3.2;self.ok('tick');self.assertIn(first-self.target_hp(),range(10,19))
            self.assertEqual(self.state['character']['knowledge_xp'][3],102)
            self.assertEqual(self.state['character']['hp'],self.character['hp'])

    def test_malformed_args_spoofed_origin_and_unsupported_target_do_not_charge(self):
        with self.running():
            before=self.snapshot()
            self.packet(action(self.target['wire_id'],extra=b'\x05Y'+struct.pack('<I',self.target['wire_id'])))
            self.packet(action(self.target['wire_id'],x=4300))
            self.packet(action(self.character['object_id']))
            self.tick(2)
            self.assertEqual(self.snapshot(),before);self.assertIsNone(self.state['casting_target'])

    def test_insufficient_mp_and_knowledge(self):
        for mp,xp in ((9,100),(10,0)):
            with self.subTest(mp=mp,xp=xp):
                self.sql('UPDATE characters SET mp=?',(mp,));self.sql('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=3',(xp,))
                with self.running():
                    self.cast();self.tick(2);self.assertEqual(self.mp(),mp);self.assertEqual(self.target_hp(),40)
                    self.assertIsNone(self.state['casting_target'])

    def test_range_and_height_boundaries(self):
        for dx,z,accepted in ((384,32,True),(385,0,False),(96,33,False)):
            with self.subTest(dx=dx,z=z):
                self.sql('UPDATE encounters SET x=?,z=?,hp=40 WHERE wire_id=?',(4208+dx,z,self.target['wire_id']))
                with self.running():
                    mp=self.mp();hp=self.state['character']['hp'];self.cast();self.tick(.661)
                    self.assertEqual(self.state['projectiles'],int(accepted));self.assertEqual(self.mp(),mp-10*accepted)
                    self.hit()
                    if accepted:self.assertEqual(self.state['character']['hp'],hp)

    def test_movement_cancels_windup_but_not_committed_flight(self):
        with self.running():
            mp=self.mp();self.cast()
            self.packet(struct.pack('<Iiii',0x239,4209,3696,0));self.tick(1)
            self.assertEqual(self.mp(),mp);self.assertEqual(self.target_hp(),40)
            self.packet(action(self.target['wire_id'],x=4209));self.tick(.661)
            self.packet(struct.pack('<Iiii',0x239,4210,3696,0));self.hit()
            self.assertEqual(self.mp(),mp-10);self.assertLess(self.target_hp(),40)

    def test_travel_discards_flight_without_refund(self):
        with self.running():
            mp=self.mp();self.launch()
            self.ok('travel',destination='K07',direction=0,kind='teleport',point=[4500,3696,0])
            self.packet(READY);self.hit()
            self.assertEqual(self.mp(),mp-10);self.assertEqual(self.target_hp(),40);self.assertEqual(self.state['projectiles'],0)

    def test_disconnect_preserves_debit_and_does_not_replay_flight(self):
        with self.running():
            mp=self.mp();self.launch()
        with self.running():
            self.hit();self.assertEqual(self.mp(),mp-10);self.assertEqual(self.target_hp(),40)
            self.assertEqual(self.state['projectiles'],0)

    def test_target_lost_before_launch_or_replaced_before_impact(self):
        with self.running():
            mp=self.mp();self.cast();self.sql("UPDATE encounters SET state='cooldown',hp=0,respawn_due_epoch_ms=2000000 WHERE wire_id=?",(self.target['wire_id'],))
            self.tick(.661);self.assertEqual(self.mp(),mp)
        self.sql("UPDATE encounters SET state='alive',hp=40,respawn_due_epoch_ms=NULL WHERE wire_id=?",(self.target['wire_id'],))
        with self.running():
            self.launch();self.sql('UPDATE encounters SET generation=generation+1 WHERE wire_id=?',(self.target['wire_id'],))
            self.hit();self.assertEqual(self.mp(),mp-10);self.assertEqual(self.target_hp(),40)
            self.assertEqual(self.state['character']['knowledge_xp'][3],100)

    def test_launch_sql_failure_rolls_back_mp(self):
        with self.running():
            self.sql("CREATE TRIGGER fail_spell BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
            before=self.snapshot();self.cast();self.now+=.661
            self.assertEqual(self.request('tick')['error'],'SQLite operation failed')
            self.assertEqual(self.snapshot(),before)

    def test_kill_failure_rolls_back_damage_growth_claim_and_allocator(self):
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
        self.sql('UPDATE knowledge_progress SET experience=169 WHERE knowledge_id=3')
        with self.running():
            self.launch();self.sql("CREATE TRIGGER fail_corpse BEFORE INSERT ON corpses BEGIN SELECT RAISE(ABORT,'injected'); END")
            after_launch=self.snapshot();self.now+=2
            self.assertEqual(self.request('tick')['error'],'SQLite operation failed')
            self.assertEqual(self.snapshot(),after_launch)

    def test_kill_manual_loot_respawn_and_late_projectile(self):
        self.sql('UPDATE encounters SET hp=1,x=4496 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            start=self.now;self.launch();self.now=start+1.001;self.launch()
            self.now=start+2.2;self.ok('tick')
            self.assertEqual(self.state['character']['kills'],1)
            self.assertEqual(self.sql('SELECT count(*) FROM kill_claims'),[(1,)])
            self.assertEqual(self.sql("SELECT loot_state FROM kill_claims"),[('pending',)])
            self.now=start+3.2;self.ok('tick')
            self.assertEqual(self.state['character']['knowledge_xp'][3],101)
            corpse=self.state['corpses'][0]
            self.packet(struct.pack('<Iiii',0x239,4496,3696,0))
            self.packet(struct.pack('<II',0x32c,corpse['wire_id']))
            item=dict(wire_id=corpse['loot_wire_id'],definition_id=135,quantity=1)
            self.packet(pickup(item,corpse['wire_id']));self.packet(place(item,0,0,1))
            self.assertEqual(self.sql("SELECT loot_state FROM kill_claims"),[('materialized',)])
            self.now=start+11;self.ok('tick')
            fresh=next(t for t in self.state['targets'] if t['spawn_key']==self.target['spawn_key'])
            self.assertNotEqual(fresh['wire_id'],self.target['wire_id'])
            self.packet(action(self.target['wire_id'],x=4496));self.tick(1)
            self.assertEqual(self.sql('SELECT count(*) FROM kill_claims'),[(1,)])

    def test_selection_notice_is_handled_without_cast_or_cost(self):
        with self.running():
            before=self.snapshot()
            reply=self.packet(bytes.fromhex('4b02000000000800'))
            self.assertTrue(reply['handled']);self.assertEqual(reply['frames'],[])
            self.assertIsNone(self.state['casting_target']);self.assertEqual(self.snapshot(),before)

    def test_late_poll_orders_impact_and_windup_by_deadline(self):
        for distance,cost in ((96,10),(288,20)):
            with self.subTest(distance=distance):
                self.sql('UPDATE characters SET mp=51')
                # Fresh victim per scenario: no previous corpse/kill state.
                self.sql('DELETE FROM corpses');self.sql('DELETE FROM kill_claims')
                self.sql("UPDATE encounters SET state='alive',hp=1,x=?,respawn_due_epoch_ms=NULL WHERE wire_id=?",(4208+distance,self.target['wire_id']))
                with self.running():
                    start=self.now;self.launch();self.now=start+1.001;self.cast()
                    self.now=start+3;self.ok('tick')
                    self.assertEqual(self.mp(),51-cost)
                    self.assertEqual(self.sql('SELECT count(*) FROM kill_claims'),[(1,)])

    def test_exact_mp_and_reconnect_cooldown(self):
        self.sql('UPDATE characters SET mp=10')
        entry=self.now
        with self.running():
            self.now=entry+.999;self.cast();self.assertIsNone(self.state['casting_target'])
            self.now=entry+1.001;self.launch();self.assertEqual(self.mp(),0)
            self.hit();self.assertLess(self.target_hp(),40)
            self.cast();self.assertIsNone(self.state['casting_target']);self.assertEqual(self.mp(),0)

    def test_stale_character_revision_does_not_charge_or_launch(self):
        with self.running():
            self.cast();self.sql('UPDATE characters SET revision=revision+1')
            before=self.snapshot();self.now+=.661
            self.assertEqual(self.request('tick')['error'],'stale character revision')
            self.assertEqual(self.snapshot(),before)

    def test_close_counterattack_can_collapse_without_replaying_flights(self):
        self.sql('UPDATE characters SET hp=1')
        with self.running():
            mp=self.mp();self.launch();self.hit()
            self.assertEqual(self.state['pending_map'],'K07');self.assertFalse(self.state['ready'])
            self.assertEqual(self.mp(),mp-10);self.assertEqual(self.state['projectiles'],0)
            hp=self.target_hp();self.packet(READY);self.tick(1);self.assertEqual(self.target_hp(),hp)


if __name__=='__main__':unittest.main()
