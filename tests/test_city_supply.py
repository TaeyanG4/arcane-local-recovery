"""Version 1.1.0: original city associations and Rust supply loop; temporary saves, no GUI."""
from pathlib import Path
import hashlib
import struct
import sys
import unittest

from arcane.arcane_protocol import FrameReader, frame
from arcane.local_world import LocalWorld
from arcane.world_protocol import serialize_player
import test_fireball as fireball
import test_dungeon_campaign as campaign
import test_magic_potion as potions
import test_client_loot_shop as native
from test_local_world import target_action
from test_rust_world import READY
from test_native_menu import body_request

ROOT = Path(__file__).resolve().parents[1]
FLAGS = (*campaign.FLAGS, '--native-dialogue', '--native-shop', '--native-sell',
         '--native-potions', '--loot-shop', '--session', '7')
CITIES = (('M07', 'M07/karim', '카림', 'karim', 6887, 7031),
          ('I09', 'I09/drugseller', '떠돌이 약장수', 'drugseller', 5360, 7120))


class CitySupplyTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick
    store = campaign.CampaignWorldTests.store
    offer = potions.MagicPotionShopTests.offer
    purchase = potions.MagicPotionShopTests.purchase
    ack = potions.MagicPotionShopTests.ack

    def setUp(self):
        campaign.CampaignWorldTests.setUp(self)
        self.sql('UPDATE characters SET gold=1000,mp=0')
        self.sql('UPDATE items SET quantity=2 WHERE definition_id=191')

    def running(self, modern=True):
        return fireball.FireballTests.running(self, FLAGS if modern else ())

    def npcs(self, city, modern=True, owner=1):
        return self.store(dict(op='npcs', owner=owner, map=city, city_supply=modern))[0]

    def visit(self, city):
        map_id, key, name, alias, x, y = city
        self.ok('command', text='travel '+map_id); self.packet(READY)
        self.ok('command', text=f'tp {x} {y}'); self.packet(READY)
        values = self.sql('SELECT wire_id,definition_id FROM npc_instances WHERE owner_id=1 AND npc_key=?', (key,))[0]
        self.npc = dict(npc_key=key, wire_id=values[0], definition_id=values[1], x=x, y=y)
        self.assertEqual(self.state['character']['map'], map_id)

    def test_preserved_name_role_anchors_and_native_full_actor(self):
        # Independent anchors, using only publicly included test helpers.
        sys.path.insert(0, str(ROOT/'inspection/field-research'))
        from probe_objects import Reader, read_sign
        from probe_skill_integration import SkillCodec
        anchors = (
            ('ec928fdfea0f80d7a132f23915ef9614decbae88b95755b94ff5d719e183c26c',0x2e7c8,0x2e841,0x2e86e),
            ('982ae76b2fc2615cddc3e3108599f12fd7b5a7da659065d53495185dbf4faea2',0x34adb,0x34b54,0x34b8f),
        )
        for city, (digest, tag, name_at, end) in zip(CITIES, anchors):
            data=(ROOT/'runtime/field'/f'{city[0]}.fld').read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(),digest)
            self.assertEqual(data,(ROOT/'inspection/extracted/Program_Executable_Files/field'/f'{city[0]}.fld').read_bytes())
            self.assertEqual(data[tag:tag+2],b'\x03\x80')
            self.assertEqual(struct.unpack_from('<HHBHHH',data,tag+2),(61,30,0,city[4],city[5],0))
            display=city[2].encode('cp949');key=city[3].encode('ascii')
            pair=bytes([len(display)])+display+bytes([len(key)])+key
            self.assertEqual(data[name_at:name_at+len(pair)],pair);self.assertEqual(data.count(pair),1)
            self.assertEqual(data[name_at+len(pair):end],bytes.fromhex('f0000000500000005000000050000000500000000100000000000100000000000000'))
            if city[0]=='M07':
                for offset in (0x21e10,0x21e3d):
                    self.assertEqual(read_sign(Reader(data,offset+2))['sign_text'].decode('cp949'),'카림의 약국')
            else:
                self.assertFalse('파하드'.encode('cp949') in data[0x33c98:])
            rows = self.npcs(city[0])['ok']; self.assertEqual(len(rows), 2 if city[0]=='M07' else 1)
            n = next(n for n in rows if n['npc_key']==city[1])
            self.assertEqual((n['display_name'], n['definition_id'], [n['x'],n['y'],n['z']]),
                             (city[2], 61, [city[4],city[5],0]))
            c = SkillCodec(); actor = c.construct()
            raw = serialize_player(LocalWorld.npc_snapshot(n))
            c.read_into(raw); self.assertEqual(c.write_actor(), raw)
            self.assertEqual(struct.unpack('<iii', c.uc.mem_read(actor+4,12)), (city[4],city[5],0))

    def test_stable_id_owner_isolation_legacy_mode_and_original_rows(self):
        old = self.npcs('K07')['ok'] + self.npcs('L12')['ok']
        for city in CITIES:
            self.assertEqual(self.npcs(city[0], modern=False)['ok'], [])
            rows = self.npcs(city[0])['ok']
            self.assertEqual(rows, self.npcs(city[0])['ok'])
            before = self.snapshot()
            self.assertEqual(self.npcs(city[0], modern=False)['ok'], [])
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(old, self.npcs('K07')['ok']+self.npcs('L12')['ok'])
        other = self.store(dict(op='create',slot=1,name='다른여행자',appearance=fireball.APPEARANCE))[0]['ok']
        for city in CITIES:
            self.assertNotEqual(self.npcs(city[0],owner=other['id'])['ok'][0]['wire_id'], self.npcs(city[0])['ok'][0]['wire_id'])
        self.assertEqual(self.sql('PRAGMA user_version'), [(9,)])

    def test_custom_placement_and_failed_creation_preserve_all_state(self):
        for city in CITIES:
            self.npcs(city[0])
            self.sql('UPDATE npc_instances SET x=x+1 WHERE npc_key=?', (city[1],))
            before = self.snapshot(); self.assertIn('error', self.npcs(city[0])); self.assertEqual(self.snapshot(), before)
            self.sql('UPDATE npc_instances SET x=x-1 WHERE npc_key=?', (city[1],))
        self.sql("DELETE FROM npc_instances WHERE map='M07'")
        self.sql('CREATE TRIGGER reject_supply AFTER INSERT ON npc_instances BEGIN SELECT RAISE(ABORT,"supply"); END')
        before = self.snapshot(); self.assertIn('error', self.npcs('M07')); self.assertEqual(self.snapshot(), before)
        self.sql('DROP TRIGGER reject_supply'); self.assertEqual(len(self.npcs('M07')['ok']), 2)

    def test_both_cities_native_mp_hp_purchase_use_and_reconnect(self):
        ids = []
        with self.running():
            for city in CITIES:
                self.visit(city); ids.append(self.npc['wire_id'])
                for definition in (193, 191):
                    q, reply = self.offer()
                    self.assertEqual(self.state['native']['action_key'], '포션 구입')
                    h = native.LootHarness()
                    h.identity(self.state['character']['object_id'], self.npc['wire_id'])
                    gold = self.state['character']['gold']
                    h.wallet(gold, q['revision']); h.open()
                    for raw in reply['frames']: h.feed(bytes.fromhex(raw))
                    h.select_potion(1 if definition==193 else 0, 1); h.confirm_potion()
                    request = h.requests[-1]; reply = self.packet(request)
                    self.assertEqual(self.state['character']['gold'], gold-(35 if definition==193 else 25))
                    responses = [frame(m,b) for m,b in FrameReader().feed(b''.join(bytes.fromhex(r) for r in reply['frames']))]
                    for raw in responses[:2]: h.feed(raw)
                    self.assertEqual(h.phase(), 0)
                    before=self.snapshot(); self.packet(request); self.assertEqual(self.snapshot(), before)
                    self.ack()
                if city[0]=='M07':
                    item=next(i for i in self.state['character']['items'] if i['definition_id']==193)
                    self.packet(potions.use_item(item['wire_id'], city[4], city[5]))
                    self.assertGreater(self.state['character']['mp'], 0)
        self.assertEqual(self.sql('SELECT npc_key,definition_id,unit_price FROM trade_receipts ORDER BY rowid'),
                         [(c[1],d,p) for c in CITIES for d,p in ((193,35),(191,25))])
        with self.running():
            self.assertEqual(self.state['character']['gold'],880)
            for city, identity in zip(CITIES,ids):
                self.visit(city); self.assertEqual(self.npc['wire_id'],identity)

    def test_chat_aliases_and_legacy_runtime_do_not_create_cities(self):
        with self.running(modern=False):
            for city in CITIES:
                self.ok('command',text='travel '+city[0]);self.packet(READY)
                self.assertEqual(self.sql('SELECT count(*) FROM npc_instances WHERE map=?',(city[0],)),[(0,)])
        with self.running():
            for city in CITIES:
                self.visit(city)
                for alias in (city[2], city[3]):
                    self.ok('command',text='talk '+alias)
                    self.ok('command',text='shop '+alias)
                    q=self.state['interaction']['quote'];self.assertEqual(q['npc_key'],city[1])
                gold=self.state['character']['gold'];self.ok('command',text='buy '+q['token']+' 1')
                self.assertEqual(self.state['character']['gold'],gold-25)

    def test_quote_cannot_cross_merchants_or_survive_travel(self):
        with self.running():
            self.visit(CITIES[0]); old,_=self.offer()
            self.visit(CITIES[1]); new,_=self.offer(); before=self.snapshot()
            self.purchase(old); self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.state['shop']['state'],'ISSUED')
            self.purchase(new,npc=old['npc_wire_id']);self.assertEqual(self.snapshot(),before)
            self.ack()
            self.ok('command',text='tp 1 1');self.packet(READY)
            self.packet(target_action(2,self.npc['wire_id']));self.assertIsNone(self.state['native'])

    def test_store_purchase_guard_and_receipt_failure_roll_back(self):
        for city in CITIES:
            npc=self.npcs(city[0])['ok'][0]
            self.sql('UPDATE characters SET map=?,x=?,y=?',(city[0],city[4],city[5]))
            c=self.store(dict(op='get',slot=0))[0]['ok']
            trade=dict(owner=1,revision=c['revision'],request_key='supply'+city[0],quantity=1,
                       definition_id=193,target_wire_id=None,stock_wire_id=110000000,
                       npc_key=city[1],npc_wire_id=npc['wire_id'])
            for change in (dict(npc_wire_id=123),dict(owner=999),dict(quantity=6),dict(definition_id=50)):
                before=self.snapshot();self.assertIn('error',self.store(dict(op='buy',trade=dict(trade,**change)))[0]);self.assertEqual(self.snapshot(),before)
            self.sql('CREATE TRIGGER reject_trade BEFORE INSERT ON trade_receipts BEGIN SELECT RAISE(ABORT,"receipt"); END')
            before=self.snapshot();self.assertIn('error',self.store(dict(op='buy',trade=trade))[0]);self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER reject_trade')
        self.assertEqual(self.sql('PRAGMA integrity_check'),[('ok',)])
        self.assertEqual(self.sql('PRAGMA foreign_key_check'),[])


if __name__ == '__main__': unittest.main()
