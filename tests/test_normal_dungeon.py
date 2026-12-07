"""Version 1.4.0: earned supplies, ordinary dungeon enemies and boss progression.
Only position/map travel and time are simulated; no resource/XP/item grants.
This is not a GUI traversal or a claim about original server balance.
"""
import copy,json,os,shutil,sqlite3,struct,unittest
from pathlib import Path
from contextlib import closing
import test_fireball as fireball
import test_mana_recovery as recovery
import test_caster_hunting as casters
import test_dungeon_campaign as campaign
import test_magic_potion as potions
from test_local_world import target_action
from test_native_menu import body_request,intent_request,token_from_body
from test_rust_world import READY,pickup,place
from arcane.skill_rules import EXPERIENCE
from test_native_sell import sell_wire

FLAGS=(*casters.FLAGS,'--higher-potions','--return-orbs','--stack-transfers','--martial-growth','--power-blade')

class NormalDungeonTests(unittest.TestCase):
    race=5
    @classmethod
    def setUpClass(cls):
        fireball.FireballTests.setUpClass.__func__(cls)
        explicit=os.environ.get('ARCANE_RUST_WORLD_TEST_BINARY')
        if explicit:
            cls.binary=Path(explicit).resolve()
            if not cls.binary.is_file():raise RuntimeError('Explicit world diagnostic is missing')
            print('world diagnostic',str(cls.binary),flush=True)
    sql=fireball.FireballTests.sql
    ok=fireball.FireballTests.ok
    packet=fireball.FireballTests.packet
    tick=fireball.FireballTests.tick
    running=fireball.FireballTests.running
    pose=recovery.MageProgressionTests.pose
    store=campaign.CampaignWorldTests.store
    purchase=potions.MagicPotionShopTests.purchase
    ack=potions.MagicPotionShopTests.ack
    offer=potions.MagicPotionShopTests.offer

    def setUp(self):
        recovery.MageProgressionTests.setUp(self)
        self.hits=0;self.potions_used=0;self.rests=0
        self.resumed=False
        checkpoint=os.environ.get('ARCANE_EARNED_DUNGEON_CHECKPOINT')
        if checkpoint:
            root=Path(__file__).resolve().parents[1]
            workspace=root.parent.parent if root.parent.name=='runs' else root
            source=Path(checkpoint).resolve()
            self.assertTrue(source.is_relative_to((workspace/'runs/dungeon-completion-research-20261207').resolve()))
            self.assertTrue(source.is_file());shutil.copy2(source,self.path)
            appearance=json.loads(self.sql('SELECT appearance FROM characters WHERE id=1')[0][0])
            self.assertEqual(sum(appearance[:4]),50)
            self.assertGreater(self.sql('SELECT count(*) FROM kill_claims')[0][0],0)
            last=self.sql('SELECT max(claimed_at_epoch_ms) FROM kill_claims')[0][0]
            self.now=100+(last-1000000)/1000+31;self.resumed=True
            print('earned checkpoint',str(source),flush=True)

    def item(self,definition):
        return next((i for i in self.state['character']['items'] if i['definition_id']==definition),None)

    def travel(self,destination):
        if self.state['character']['map']!=destination:
            self.ok('command',text='travel '+destination);self.packet(READY)

    def at_npc(self,key):
        self.travel(key.split('/')[0])
        row=self.sql('SELECT wire_id,x,y,npc_key FROM npc_instances WHERE owner_id=1 AND npc_key=?',(key,))[0]
        self.npc=dict(zip(('wire_id','x','y','npc_key'),row))
        self.pose(self.npc['x'],self.npc['y'])

    def menu(self,key,selection):
        self.at_npc(key);c=self.state['character']
        opened=self.packet(target_action(2,self.npc['wire_id'],c['x'],c['y']))
        self.assertIsNotNone(self.state['native'],opened)
        reply=self.packet(body_request(selection))
        token=token_from_body(bytes.fromhex(''.join(reply['frames'])))
        self.packet(intent_request(token));self.ack()

    def rest(self,x,y):
        self.pose(x,y)
        for _ in range(90):
            c=self.state['character'];self.assertGreater(c['hp'],0)
            if c['hp']>=c['base_levels'][3]*4 and c['nutrition']['pp']>=30:return
            self.tick(10.01);self.rests+=1
        self.fail('natural recovery did not restore the living actor')

    def use_hp(self):
        item=self.item(191)
        if item is None:
            self.checkpoint('no-potions')
            print('targets',[(t['spawn_key'],t['hp'],t['x'],t['y']) for t in self.state['targets']],flush=True)
        self.assertIsNotNone(item,'earned HP potions exhausted')
        c=self.state['character'];hp=c['hp']
        self.packet(potions.use_item(item['wire_id'],c['x'],c['y']))
        self.assertGreater(self.state['character']['hp'],hp);self.potions_used+=1

    def hunt(self,key,definition):
        target=next(t for t in self.state['targets'] if t['spawn_key']==key)
        identity=target['wire_id'];generation=target['generation'];map_name=target['map']
        self.assertEqual(target['hp'],target['max_hp'])
        # Approach the neutral chicken from the north, outside the rat's
        # 128px detection circle. Keep that position rather than dragging the
        # player around a moving target on every simulated attack.
        anchor=(target['x'],target['y']-64) if key.startswith('K07/fowl') else (target['x']-32,target['y'])
        # Native static navigation confirms the west side is blocked here.
        # The east approaches are clear, within reach and visible to the enemy.
        if key in ('OLD/sword/09','OLD/archer/06'):anchor=(target['x']+32,target['y'])
        self.pose(*anchor)
        stale=0
        threshold=45 if definition==2054 else 18
        for _ in range(150):
            prior_hp=target['hp']
            c=self.state['character'];self.assertEqual(c['map'],map_name,'rescue is not a successful hunt')
            self.assertGreater(c['hp'],0)
            if c['hp']<min(max(30,threshold),c['base_levels'][3]*2):self.use_hp()
            c=self.state['character']
            self.packet(target_action(1,identity,c['x'],c['y']));self.hits+=1
            # Native DEX11 retry37 ticks at nominal66ms = 2.442 seconds.
            # Keep 2.5s even when earned DEX later makes the client faster.
            for _ in range(38):
                self.tick(.066)
                self.assertEqual(self.state['character']['map'],map_name,'defeated before loot')
                self.assertGreater(self.state['character']['hp'],0,'defeated before loot')
                if not any(t['wire_id']==identity for t in self.state['targets']):break
                if self.state['character']['hp']<threshold:self.use_hp()
            target=next((t for t in self.state['targets'] if t['wire_id']==identity),None)
            if target is None:break
            stale=stale+1 if target['hp']==prior_hp else 0
            self.assertLess(stale,8,('no combat progress',key,anchor,target['x'],target['y'],target['hp']))
        else:self.fail('normal cadence did not finish hunt')
        drop=next(d for d in self.state['corpses'] if d['spawn_key']==key and d['generation']==generation)
        self.pose(drop['x'],drop['y'])
        item=dict(wire_id=drop['loot_wire_id'],definition_id=definition,quantity=1)
        self.packet(struct.pack('<II',0x32c,drop['wire_id']))
        self.packet(pickup(item,drop['wire_id']));self.packet(place(item,0,0,1))
        self.assertIsNone(self.state['held_item'])
        self.assertIn(item['wire_id'],[i['wire_id'] for i in self.state['character']['items']])

    def hp_count(self):
        return sum(i['quantity'] for i in self.state['character']['items'] if i['definition_id']==191)

    def refill(self,target=5):
        self.at_npc('K07/pharmacist');self.rest(self.npc['x'],self.npc['y'])
        while self.hp_count()<target:
            before=self.hp_count();quantity=min(5,target-before)
            self.assertGreaterEqual(self.state['character']['gold'],quantity*25)
            q,_=self.offer();self.purchase(q,definition=191,quantity=quantity);self.ack()
            self.assertEqual(self.hp_count(),before+quantity)

    def equip(self,definition,slot):
        c=self.state['character']
        for old in list(c['items']):
            if old['container']==1 and old['slot'] in ({slot,9} if slot==3 else {slot}) and old['definition_id']!=definition:
                self.packet(pickup(old,c['object_id']));self.packet(place(old,0,0,3))
        item=self.item(definition);c=self.state['character']
        self.packet(pickup(item,c['object_id']));self.packet(place(item,1,slot,1))
        self.assertEqual(self.item(definition)['container'],1)

    def checkpoint(self,name):
        c=self.state['character']
        print(name,json.dumps(dict(hp=c['hp'],gold=c['gold'],stats=c['base_levels'],
            sword=c['knowledge_xp'][18],kills=c['kills'],hits=self.hits,potions=self.potions_used,
            seconds=round(self.now-100,2)),ensure_ascii=False),flush=True)

    def sell_bones(self):
        self.at_npc('K07/general_store')
        while self.item(2031):
            c=self.state['character'];item=self.item(2031)
            self.packet(target_action(2,self.npc['wire_id'],c['x'],c['y']))
            self.packet(body_request('전리품 판매'));self.packet(struct.pack('<II',0x32c,self.npc['wire_id']))
            quote=self.state['shop'];gold=c['gold']
            self.packet(sell_wire(item['wire_id'],quote['epoch'],self.npc['wire_id'],definition=2031))
            self.ack();self.assertEqual(self.state['character']['gold'],gold+7)

    def continue_dungeon(self):
        if not self.resumed:
            self.equip(113,17)
            self.menu('K07/instructor','임무 수락')
            for town in ('L12','I09','M07'):self.travel(town)
            before=self.state['character']['gold'];self.menu('K07/instructor','임무 납품')
            self.assertEqual(self.state['character']['gold'],before+400)
            for definition,key,slot in ((81,'캡50G 구입',15),(92,'레깅75G 구입',3),(98,'건틀렛50G 구입',8)):
                self.menu('M07/yahya',key);self.equip(definition,slot)
            self.checkpoint('armored')
        self.travel('OLD')
        route=self.sql("SELECT spawn_key FROM encounters WHERE map='OLD' AND spawn_key<>'OLD/acheron/01' AND spawn_key NOT IN (SELECT spawn_key FROM kill_claims WHERE owner_id=1) ORDER BY wire_id")
        for (key,) in route:
            self.sell_bones();self.refill()
            if self.state['character']['base_levels'][0]>=25 and self.item(86) is None:
                self.menu('M07/yahya','아머85G 구입');self.equip(86,4)
            self.travel('OLD');self.rest(1060,932)
            self.hunt(key,2031);self.checkpoint(key)
        self.sell_bones();self.prepare_boss()
        self.save_evidence('funded')
        self.refill(44);self.travel('OLD');self.rest(1060,932)
        self.checkpoint('boss-supplied');self.save_evidence('before-boss')
        self.hunt('OLD/acheron/01',2054);self.checkpoint('acheron')
        self.assertEqual(self.sql("SELECT count(*) FROM kill_claims WHERE spawn_key='OLD/acheron/01'"),[(1,)])
        self.assertEqual(self.sql("SELECT state,respawn_due_epoch_ms FROM encounters WHERE spawn_key='OLD/acheron/01'"),[('defeated',None)])
        self.assertIsNotNone(self.item(2054))
        self.travel('K07');self.rest(3744,3696)
        self.save_evidence('finished')

    def prepare_boss(self):
        # A normal supply plan: earn the shortfall at the first skeleton,
        # sell bones at the established7gold, buy low potions at25gold.
        # No XP, HP, gold, item, encounter or quest state is edited.
        needed=max(0,44-self.hp_count())*25
        farmed=0
        for _ in range(80):
            if self.state['character']['gold']>=needed:break
            self.travel('OLD');self.rest(1060,932)
            for _ in range(4):
                if any(t['spawn_key']=='OLD/sword/01' for t in self.state['targets']):break
                self.tick(10.01)
            self.hunt('OLD/sword/01',2031);farmed+=1
            bones=sum(i['definition_id']==2031 for i in self.state['character']['items'])
            if bones>=8 or self.state['character']['gold']+bones*7>=needed:
                self.sell_bones();self.checkpoint('preparation-'+str(farmed))
        else:self.fail('earned boss supplies did not become affordable')
        self.assertGreaterEqual(self.state['character']['gold'],max(0,44-self.hp_count())*25)

    def save_evidence(self,name):
        destination=os.environ.get('ARCANE_DUNGEON_EVIDENCE')
        if destination:
            root=Path(__file__).resolve().parents[1]
            workspace=root.parent.parent if root.parent.name=='runs' else root
            directory=Path(destination).resolve()
            self.assertTrue(directory.is_relative_to((workspace/'runs/dungeon-completion-research-20261207').resolve()))
            directory.mkdir(parents=True,exist_ok=True);out=directory/(name+'.sqlite3')
            self.assertFalse(out.exists())
            with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(out)) as dst:src.backup(dst)
            (directory/(name+'.json')).write_text(json.dumps(dict(now=self.now,character=self.state['character']),ensure_ascii=False,indent=2),encoding='utf-8')

    def test_earned_quest_sword_and_dungeon_progression(self):
        if self.resumed:
            with self.running(FLAGS):
                self.continue_dungeon();saved=copy.deepcopy(self.state['character'])
            self.verify_reconnect(saved)
            return
        with self.running(FLAGS):
            c=self.state['character'];self.assertEqual(sum(c['appearance'][:4]),50)
            self.assertEqual(c['gold'],0);self.assertEqual(c['knowledge_xp'][18],100)
            self.menu('K07/instructor','임무 수락')
            for _ in range(3):
                self.rest(3744,3696);self.tick(8.01);self.hunt('K07/fowl/01',135)
                self.checkpoint('chicken')
            self.menu('K07/instructor','임무 납품')
            self.menu('K07/instructor','버클러 보상');self.menu('K07/instructor','대거 보상')
            self.assertEqual(self.state['character']['gold'],750)
            self.equip(50,16);self.checkpoint('quest')
            for _ in range(100):
                if self.state['character']['knowledge_xp'][18]>=EXPERIENCE[5]:break
                self.rest(3744,3696);self.tick(8.01);self.hunt('K07/fowl/01',135)
            self.assertGreaterEqual(self.state['character']['knowledge_xp'][18],EXPERIENCE[5])
            self.checkpoint('sword5')
            self.menu('M07/yahya','쇼트 소드 구입 (115골드, 힘10/검술5)')
            dagger=self.item(50);c=self.state['character']
            self.packet(pickup(dagger,c['object_id']));self.packet(place(dagger,0,0,3))
            self.equip(58,16);self.refill();self.checkpoint('supplied')
            self.travel('OLD');self.rest(1060,932)
            self.hunt('OLD/sword/01',2031);self.checkpoint('first-skeleton')
            self.assertIsNotNone(self.item(2031))
            self.continue_dungeon()
            saved=copy.deepcopy(self.state['character'])
        self.verify_reconnect(saved)

    def verify_reconnect(self,saved):
        with self.running(FLAGS):
            for key in ('gold','items','kills','knowledge_xp','base_points'):
                self.assertEqual(self.state['character'][key],saved[key],key)
            self.assertEqual(self.sql("SELECT count(*) FROM kill_claims WHERE spawn_key='OLD/acheron/01'"),[(1,)])
            self.assertEqual(self.sql("SELECT state FROM encounters WHERE spawn_key='OLD/acheron/01'"),[('defeated',)])

if __name__=='__main__':unittest.main()
