"""Munt service identity, transactional purchases and cross-map lifetime."""
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

from arcane.character_store import CharacterStore, SaveError, POTION_ID
from arcane.local_world import LocalWorld
from arcane.world_protocol import serialize_player, spawn
from test_local_world import APPEARANCE
from test_native_menu import READY, body_request
from test_native_shop import buy_wire
from arcane.world_protocol import UNASSIGNED_ID


class JamieTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=CharacterStore(Path(temp.name)/'munt.sqlite3')
        c=self.store.create(0,'Munt',APPEARANCE)
        self.store.claim_grant(c['id'])
        with self.store.connect() as db:
            db.execute('UPDATE characters SET gold=500 WHERE id=?',(c['id'],))
            db.execute('UPDATE items SET quantity=2 WHERE definition_id=?',(POTION_ID,))
        self.sent=[]
        self.world=LocalWorld(self.store.get(0),self.store,self.sent.append,lambda _:None,
                              native_dialogue=True,native_shop=True,native_sell=True)
        self.world.enter();self.world.packet(0x370,READY)
        self.k07=list(self.world.npc_rows)
        self.world.command('travel l12')
        self.assertEqual(self.store.get(0)['map'],'K07')
        self.world.packet(0x370,READY)
        self.jamie=self.world.npc_rows[0]
        self.world.packet(0x239,struct.pack('<Iiii',0x239,3520,1872,0))

    def offer(self):
        self.assertTrue(self.world.open_native(self.jamie['wire_id']))
        self.world.native_body_request(body_request('포션 구입'))
        self.world.native_shop_request(struct.pack('<II',0x32c,self.jamie['wire_id']))
        self.assertEqual(self.world.shop['npc_key'],'L12/jamie')
        return dict(self.world.shop)

    def test_original_identity_native_population_and_lazy_stable_ids(self):
        row=self.jamie
        self.assertEqual((row['npc_key'],row['definition_id'],row['x'],row['y']),
                         ('L12/jamie',63,3440,1872))
        raw=self.world.field.path.read_bytes()
        self.assertEqual(raw[0x32dd4:0x32dd4+13],bytes.fromhex('3f001e0000700d500700000000'))
        self.assertIn('제이미의 약국'.encode('cp949'),raw)
        from test_client_arrival import ArrivalCodec
        codec=ArrivalCodec();codec.construct()
        codec.read_into(serialize_player(self.world.character))
        codec.local_owner(self.world.player_id)
        actor=codec.construct()
        wire=serialize_player(LocalWorld.npc_snapshot(row));codec.read_into(wire)
        self.assertEqual(codec.write_actor(),wire)
        codec.call(0x4c2b00,0x58dd1c,[actor])
        self.assertEqual(codec.call(0x4cca00,0x58cd28,[row['wire_id']]),actor)
        self.assertIn(spawn(LocalWorld.npc_snapshot(row)),b''.join(self.sent))
        self.assertNotIn(row['wire_id'],self.world.targets)
        self.assertEqual(self.store.ensure_npcs(row['owner_id'],'K07'),self.k07)
        self.assertEqual(CharacterStore(self.store.path).ensure_npcs(row['owner_id'],'L12'),[row])
        other=self.store.create(1,'Other',APPEARANCE)
        self.assertNotEqual(self.store.ensure_npcs(other['id'],'L12')[0]['wire_id'],row['wire_id'])

    def test_buy_receipt_duplicate_and_return_keep_actual_merchant(self):
        q=self.offer();request=buy_wire(q['stock_wire_id'],2,self.jamie['wire_id'])
        self.world.native_buy_request(request)
        c=self.store.get(0)
        self.assertEqual(c['gold'],450)
        self.assertEqual(self.store.trade_receipt(c['id'],q['request_key'])['npc_key'],'L12/jamie')
        self.world.native_buy_request(request);self.assertEqual(self.store.get(0),c)
        self.world.native_close_ack(struct.pack('<I',0x383))
        self.world.command('home');self.world.packet(0x370,READY)
        self.assertEqual(self.world.npc_rows,self.k07)
        self.world.command('travel l12');self.world.packet(0x370,READY)
        self.assertEqual(self.world.npc_rows,[self.jamie])
        self.assertEqual(self.store.get(0)['items'],c['items'])
        self.assertEqual(self.store.get(0)['gold'],450)

    def test_wrong_merchant_map_stale_quote_and_custom_placement_rejected(self):
        q=self.offer();c=self.store.get(0)
        potion=next(i for i in c['items'] if i['definition_id']==POTION_ID)
        for key,npc in (('K07/pharmacist',self.jamie['wire_id']),
                        ('K07/food',self.k07[0]['wire_id']),
                        ('L12/jamie',self.k07[0]['wire_id'])):
            with self.subTest(key=key),self.assertRaises(SaveError):
                self.store.buy_potion(c['id'],c['revision'],'wrong',1,potion['wire_id'],
                                      q['stock_wire_id'],npc,npc_key=key)
        self.assertEqual(self.store.get(0),c)
        self.world.command('home');self.world.packet(0x370,READY)
        before=self.store.get(0)
        self.world.native_buy_request(buy_wire(q['stock_wire_id'],1,self.jamie['wire_id']))
        self.assertEqual(self.store.get(0),before)
        with self.store.connect() as db:
            db.execute("UPDATE npc_instances SET x=x+1 WHERE npc_key='L12/jamie'")
        with self.assertRaises(SaveError): self.store.ensure_npcs(c['id'],'L12')

    def test_sql_abort_then_send_failure_reconnects_to_only_committed_purchase(self):
        q=self.offer();c=self.store.get(0)
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER stop_buy BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,'injected'); END")
        request=buy_wire(q['stock_wire_id'],1,self.jamie['wire_id'])
        with self.assertRaises(sqlite3.IntegrityError): self.world.native_buy_request(request)
        self.assertEqual(self.store.get(0),c)
        with self.store.connect() as db: db.execute('DROP TRIGGER stop_buy')
        # A failed connection is discarded; reconnect with a full authoritative snapshot.
        world=LocalWorld(c,self.store,self.sent.append,lambda _:None,native_dialogue=True,native_shop=True)
        self.world=world;world.enter();world.packet(0x370,READY)
        q=self.offer()
        def fail(_): raise OSError('injected response failure')
        world.send=fail
        with self.assertRaises(OSError): world.native_buy_request(buy_wire(q['stock_wire_id'],1,self.jamie['wire_id']))
        saved=self.store.get(0);self.assertEqual(saved['gold'],475)
        self.assertEqual(self.store.trade_receipt(saved['id'],q['request_key'])['npc_key'],'L12/jamie')
        sent=[];restored=LocalWorld(saved,self.store,sent.append,lambda _:None)
        restored.enter();self.assertIn(serialize_player(saved),sent[0])

    def test_command_purchase_and_alias_cannot_cross_merchant(self):
        self.world.command('talk jamie');self.world.command('shop kelly')
        self.assertIsNone(self.world.interaction['quote'])
        self.world.command('shop jamie');q=dict(self.world.interaction['quote'])
        self.world.command('buy '+q['token']+' 1')
        self.assertEqual(self.store.get(0)['gold'],475)
        self.assertEqual(self.store.trade_receipt(self.world.character['id'],q['token'])['npc_key'],'L12/jamie')


class MuntHuntTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=CharacterStore(Path(temp.name)/'hunt.sqlite3')
        c=self.store.create(0,'Hunter',APPEARANCE)
        self.sent=[];self.now=0
        self.world=LocalWorld(c,self.store,self.sent.append,lambda _:None,
                              clock=lambda:self.now,wall_clock=lambda:1000+self.now)
        self.world.enter();self.world.packet(0x370,READY)
        self.k07=self.store.load_encounters(c['id'],'K07')
        self.world.command('travel l12');self.world.packet(0x370,READY)

    def near(self,target):
        dx=-64 if target['definition_id']==205 else 64
        self.world.packet(0x239,struct.pack('<Iiii',0x239,target['x']+dx,target['y'],0))

    def kill(self,definition):
        target=next(row for row in self.world.targets.values() if row['definition_id']==definition)
        self.near(target)
        with self.store.connect() as db: db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target['wire_id'],))
        self.world.install_encounters(self.store.load_encounters(self.world.character['id'],'L12'))
        self.now+=1;self.world.attack(target['wire_id'])
        return target

    def test_damage_generations_corpses_and_loot_survive_two_maps(self):
        w=self.world;owner=w.character['id']
        self.assertEqual(len(w.targets),2)
        self.assertEqual(len(w.npc_rows),1)
        target=self.kill(205);corpse=w.corpses[target['wire_id']]
        rat=self.kill(209)
        self.assertIsNone(w.corpses[rat['wire_id']]['loot_wire_id'])
        w.command('home');w.packet(0x370,READY)
        self.assertNotIn(target['wire_id'],w.corpses)
        self.assertEqual(self.store.load_encounters(owner,'K07'),self.k07)
        saved=self.store.get(0);w.attack(target['wire_id']);self.assertEqual(self.store.get(0),saved)
        self.now=10;w.command('travel l12');w.packet(0x370,READY)
        replacement=next(row for row in w.targets.values() if row['definition_id']==205)
        self.assertEqual(replacement['generation'],2)
        self.assertNotEqual(replacement['wire_id'],target['wire_id'])
        self.assertIn(corpse['wire_id'],w.corpses)
        self.near(target)
        w.packet(0x32c,struct.pack('<II',0x32c,corpse['wire_id']))
        w.packet(0x23e,struct.pack('<IBIIIII',0x23e,0,corpse['loot_wire_id'],corpse['loot_wire_id'],135,0,corpse['wire_id']))
        self.assertEqual(w.held_item['wire_id'],corpse['loot_wire_id'])
        # Native bag transfers always send slot0; the bag chooses its free slot.
        w.packet(0x232,struct.pack('<IBIIBBBB',0x232,0,corpse['loot_wire_id'],UNASSIGNED_ID,0,0,0,1))
        saved=self.store.get(0)
        self.assertEqual(saved['kills'],2)
        self.assertEqual(sum(i['definition_id']==135 for i in saved['items']),1)
        restored=LocalWorld(saved,self.store,lambda _:None,lambda _:None,
                            clock=lambda:10,wall_clock=lambda:1010)
        restored.enter();self.assertEqual(restored.character['items'],saved['items'])
        self.assertIn(replacement['wire_id'],restored.targets)
        other=self.store.create(1,'Second',APPEARANCE)
        new=self.store.ensure_encounters(other['id'],'L12')
        self.assertTrue({r['wire_id'] for r in new}.isdisjoint(restored.targets))

    def test_cross_map_collapse_commits_before_failure_and_reconnect(self):
        w=self.world;target=next(iter(w.targets.values()));self.near(target)
        with self.store.connect() as db: db.execute('UPDATE characters SET hp=1')
        w.publish(self.store.get(0))
        def fail(_): raise OSError('injected map return send failure')
        w.send=fail
        with self.assertRaises(OSError): w.attack(target['wire_id'])
        saved=self.store.get(0)
        self.assertEqual((saved['map'],saved['x'],saved['y'],saved['battle_mode']),('K07',4208,3696,0))
        self.assertGreater(saved['hp'],1)
        self.assertEqual(w.counter_attacks,[])
        restored=LocalWorld(saved,self.store,lambda _:None,lambda _:None)
        restored.enter();restored.packet(0x370,READY)
        self.assertEqual(len(restored.targets),3)
        self.assertNotIn(target['wire_id'],restored.targets)
        self.assertEqual(restored.portal_occupied,restored.portals_at_position())

    def test_failed_population_and_custom_or_partial_rows_preserve_state(self):
        w=self.world;owner=w.character['id'];rows=self.store.load_encounters(owner,'L12')
        with self.store.connect() as db:
            db.execute("UPDATE encounters SET hp=17 WHERE spawn_key='L12/fowl/01'")
        self.assertEqual(self.store.ensure_encounters(owner,'L12')[0]['hp'],17)
        w.command('home');w.packet(0x370,READY);saved=self.store.get(0)
        def fail(_): raise OSError('injected population send failure')
        w.send=fail
        with self.assertRaises(OSError): w.command('travel l12')
        self.assertEqual(self.store.get(0),saved)
        with self.store.connect() as db:
            db.execute("UPDATE encounters SET x=x+1 WHERE spawn_key='L12/fowl/01'")
        with self.assertRaises(SaveError): self.store.ensure_encounters(owner,'L12')
        with self.store.connect() as db:
            db.execute("UPDATE encounters SET x=x-1 WHERE spawn_key='L12/fowl/01'")
            db.execute("DELETE FROM encounters WHERE spawn_key='L12/rat/01'")
        with self.assertRaises(SaveError): self.store.ensure_encounters(owner,'L12')
        self.assertEqual(self.store.get(0),saved)

    def test_native_l12_player_jamie_and_both_species_population(self):
        from test_client_arrival import ArrivalCodec
        c=ArrivalCodec();player=c.construct();c.read_into(serialize_player(self.world.character))
        c.local_owner(self.world.player_id)
        actors=[LocalWorld.npc_snapshot(self.world.npc_rows[0]),*self.world.targets.values()]
        for snapshot in actors:
            actor=c.construct();wire=serialize_player(snapshot)
            c.read_into(wire);self.assertEqual(c.write_actor(),wire)
            c.call(0x4c2b00,0x58dd1c,[actor])
            self.assertEqual(c.call(0x4cca00,0x58cd28,[snapshot['object_id']]),actor)
            self.assertEqual(struct.unpack('<iii',c.uc.mem_read(actor+4,12)),
                             (snapshot['x'],snapshot['y'],snapshot['z']))
            self.assertIn(spawn(snapshot),b''.join(self.sent))
        self.assertEqual(c.call(0x4cca00,0x58cd28,[self.world.player_id]),player)


if __name__=='__main__': unittest.main()
