"""Four-town progression through the original NPC menu and Rust travel barrier.

Uses disposable saves. Town names/quest flags are original evidence; the
prerequisite, order-free admission and 400 gold are explicit local policy.
"""
from contextlib import contextmanager
import json
import struct
import unittest

import test_fireball as fireball
import test_dungeon_campaign as campaign
import test_monster_ai as monsters
from test_local_world import target_action
from test_native_menu import body_request, intent_request
from test_rust_world import READY, pickup

KEY='local_marathon_v1'


class JourneyTests(unittest.TestCase):
    setUpClass=classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp=campaign.CampaignWorldTests.setUp
    store=campaign.CampaignWorldTests.store
    sql=fireball.FireballTests.sql
    snapshot=fireball.FireballTests.snapshot
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    pose=monsters.MonsterWorldTests.pose

    @contextmanager
    def running(self):
        with fireball.FireballTests.running(self,(*campaign.FLAGS,'--native-dialogue','--deterministic-tokens')):
            yield

    def training_done(self):
        self.sql("INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(1,'local_chickenmeat_v1','completed')")
        for key in ('local_quest_buckler_v1','local_quest_dagger_v1'):
            self.sql("INSERT INTO inventory_grants(owner_id,grant_key,state) VALUES(1,?,'claimed')",(key,))

    def visits(self):
        return [r[0].rsplit('/',1)[1] for r in self.sql("SELECT quest_key FROM quest_progress WHERE owner_id=1 AND quest_key LIKE ? ORDER BY quest_key",(KEY+'/visit/%',))]

    def progress(self):
        return self.sql('SELECT state,reward_gold,completion_receipt FROM quest_progress WHERE owner_id=1 AND quest_key=?',(KEY,))

    def select(self,expected):
        npc=self.sql("SELECT wire_id FROM npc_instances WHERE npc_key='K07/instructor'")[0][0]
        self.packet(target_action(2,npc))
        self.assertEqual(self.state['native']['verb'],expected)
        out=self.packet(body_request(self.state['native']['action_key']))
        # Original native SetEvent script, same audited body/continuation path.
        self.assertTrue(any(b'SetEvent('.hex() in f for f in out['frames']))
        return intent_request(self.state['native']['intent']['token'])

    def commit(self,verb):
        request=self.select(verb);out=self.packet(request)
        self.packet(struct.pack('<I',0x383))
        return request,out

    def travel(self,map_id):
        self.ok('command',text='travel '+map_id);self.packet(READY)
        self.assertEqual(self.state['character']['map'],map_id)

    def tour(self):
        for map_id in ('M07','I09','L12','K07'):self.travel(map_id)
        self.pose(4208,3696)

    def test_native_accept_any_order_tour_return_reward_and_reconnect(self):
        self.training_done()
        with self.running():
            request,_=self.commit('journeyaccept')
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.visits(),['K07'])
            self.ok('command',text='travel M07');self.assertEqual(self.visits(),['K07'])
            self.packet(READY);self.assertEqual(self.visits(),['K07','M07'])
            before=self.snapshot();self.packet(READY);self.assertEqual(self.snapshot(),before)
            self.travel('M08');self.assertEqual(self.visits(),['K07','M07'])
            self.travel('I09');self.travel('L12');self.travel('K07');self.pose(4208,3696)
            gold=self.state['character']['gold'];request,_=self.commit('journeyturnin')
            self.assertEqual(self.state['character']['gold'],gold+400)
            self.assertEqual(self.progress()[0][:2],('completed',400))
            self.assertRegex(self.progress()[0][2],r'^[0-9a-f]{24}$')
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
        with self.running():
            before=self.snapshot();self.ok('command',text='talk instructor');self.ok('command',text='journey turnin')
            self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.visits(),['I09','K07','L12','M07'])

    def test_training_prerequisite_missing_towns_and_wrong_context(self):
        with self.running():
            self.ok('command',text='talk instructor');before=self.snapshot()
            self.ok('command',text='journey accept');self.assertEqual(self.snapshot(),before)
        self.training_done()
        with self.running():
            self.ok('command',text='journey accept');self.assertFalse(self.progress())
            self.ok('command',text='talk instructor');self.ok('command',text='journey accept')
            before=self.snapshot();self.ok('command',text='journey accept');self.assertEqual(self.snapshot(),before)
            self.ok('command',text='journey turnin');self.assertEqual(self.snapshot(),before)
            self.pose(4500,3696);before=self.snapshot()
            self.ok('command',text='journey turnin');self.assertEqual(self.snapshot(),before)

    def test_visit_insert_failure_rolls_back_position_and_ready_retry(self):
        self.training_done()
        with self.running():
            self.commit('journeyaccept');self.ok('command',text='travel L12')
            self.sql("CREATE TRIGGER reject_visit BEFORE INSERT ON quest_progress WHEN NEW.quest_key='local_marathon_v1/visit/L12' BEGIN SELECT RAISE(ABORT,'visit'); END")
            before=self.snapshot();self.assertIn('error',self.request('packet',hex=READY.hex()))
            self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.state['character']['map'],'K07')
            self.sql('DROP TRIGGER reject_visit');self.packet(READY)
            self.assertEqual(self.state['character']['map'],'L12')
            self.assertEqual(self.visits(),['K07','L12'])

    def test_pending_disconnect_does_not_credit_but_committed_visit_survives(self):
        self.training_done()
        with self.running():
            self.commit('journeyaccept');self.ok('command',text='travel I09')
        with self.running():
            self.assertEqual(self.state['character']['map'],'K07')
            self.assertEqual(self.visits(),['K07']);self.travel('I09')
        with self.running():
            self.assertEqual(self.state['character']['map'],'I09')
            self.assertEqual(self.visits(),['I09','K07'])

    def test_reward_sql_failure_rolls_back_and_reissued_intent_can_finish(self):
        self.training_done()
        with self.running():
            self.commit('journeyaccept');self.tour()
            self.sql("CREATE TRIGGER reject_reward BEFORE UPDATE OF gold ON characters WHEN NEW.gold>OLD.gold BEGIN SELECT RAISE(ABORT,'reward'); END")
            request=self.select('journeyturnin');before=self.snapshot()
            self.assertIn('error',self.request('packet',hex=request.hex()))
            self.assertEqual(self.snapshot(),before)
            self.sql('DROP TRIGGER reject_reward')
            self.packet(request);self.assertEqual(self.snapshot(),before)
            self.packet(struct.pack('<I',0x383));self.commit('journeyturnin')
            self.assertEqual(self.progress()[0][:2],('completed',400))

    def test_movement_stales_native_intent_and_held_item_blocks_chat(self):
        self.training_done()
        with self.running():
            request=self.select('journeyaccept');self.pose(4216,3696)
            before=self.snapshot();self.packet(request);self.assertEqual(self.snapshot(),before)
            self.packet(struct.pack('<I',0x383))
            self.ok('command',text='talk instructor')
            item=next(i for i in self.state['character']['items'] if i['definition_id']==191)
            self.packet(pickup(item,self.state['character']['object_id']))
            self.ok('command',text='journey accept');self.assertFalse(self.progress())

    def test_preacceptance_visits_are_not_retroactive_and_ready_blocks_mutation(self):
        self.training_done()
        with self.running():
            self.travel('I09');self.travel('K07');self.pose(4208,3696)
            self.commit('journeyaccept');self.assertEqual(self.visits(),['K07'])
            self.ok('command',text='talk instructor');self.ok('command',text='travel L12')
            before=self.snapshot();self.ok('command',text='journey turnin')
            self.assertEqual(self.snapshot(),before);self.assertEqual(self.visits(),['K07'])
            self.packet(READY);self.assertEqual(self.visits(),['K07','L12'])

    def test_gold_limit_preserves_unclaimed_reward_until_room_is_available(self):
        self.training_done()
        with self.running():
            self.commit('journeyaccept');self.tour()
        self.sql('UPDATE characters SET gold=2147483248 WHERE id=1')
        with self.running():
            before=self.snapshot();self.commit('journeyturnin')
            self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.progress()[0],('active',0,None))
        self.sql('UPDATE characters SET gold=2147483247 WHERE id=1')
        with self.running():
            self.commit('journeyturnin')
            self.assertEqual(self.state['character']['gold'],2147483647)
            self.assertEqual(self.progress()[0][:2],('completed',400))

    def test_original_flags_and_birthplace_town_ids_are_evidence_only(self):
        catalog=json.loads((campaign.ROOT/'arcane/data/original-catalog.json').read_text(encoding='utf-8'))
        for symbol,value in (('QUEST_SPINO',1),('QUEST_MOONT',2),('QUEST_SELLIAN',3),('QUEST_HELLOS',4)):
            self.assertEqual(catalog['quests'][symbol]['id'],value)
        self.assertTrue({'K07','L12','I09','M07'}<=catalog['birthplaces'].keys())


if __name__=='__main__':unittest.main(verbosity=2)
