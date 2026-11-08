"""Soul 1270 persistence, original x86 parity, and disposable loopback checks."""
import json
import runpy
import socket
import sqlite3
import struct
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from arcane.arcane_protocol import frame
from arcane.character_store import BUCKLER_GRANT_KEY, CharacterStore, SaveError
from arcane.local_probe import Handler, create_server
from arcane.local_world import LocalWorld
from arcane.skill_rules import (CAT_ABILITY, EXPERIENCE, POINTS, grow_soul_once,
                         initial_points, maximum_mp, soul_cap, stat_levels)
from test_local_world import APPEARANCE
from test_local_login import LOGIN_WIRE, receive_wire
from test_native_menu import body_request, intent_request, token_from_body
from arcane.world_protocol import (batch, cat_effect, event, health, mana, serialize_player,
                            soul_experience)

ROOT=Path(__file__).resolve().parents[1]
READY=struct.pack('<IH',0x370,0xffff)


def cat_action(mode=0,args=((7,CAT_ABILITY),),path=()):
    wire=bytearray(struct.pack('<IHHB',0x231,4208,3696,mode)+b'\x19\x04O'+bytes([len(args)]))
    for kind,value in args:
        wire.extend(bytes([kind])+b'Y')
        wire.extend(struct.pack('<H' if kind==7 else '<I',value))
    wire.extend(b'\x19'+bytes([len(path)])+b'\x19')
    for x,y in path: wire.extend(struct.pack('<HH',x,y))
    return bytes(wire)


class SoulRulesTests(unittest.TestCase):
    def test_original_growth_rows_caps_and_initial_normalization(self):
        result=json.loads((ROOT/'inspection/astra-first-skill/integration-result.json').read_text(encoding='utf-8'))
        for row in result['growth']['rows']:
            with self.subTest(levels=row['starting_levels']):
                before=initial_points(row['starting_levels'])
                self.assertEqual(before,tuple(map(int,row['points_before'])))
                self.assertEqual(grow_soul_once(before),tuple(map(int,row['points_after'])))
        self.assertEqual(stat_levels(initial_points([99]*4)),(87,87,88,88))
        self.assertEqual(EXPERIENCE[50],63118)
        self.assertEqual(EXPERIENCE[100],1022268)
        self.assertEqual(soul_cap(6),100)
        self.assertEqual(soul_cap(0),50)
        with self.assertRaises(ValueError): soul_cap(11)
        self.assertEqual(maximum_mp((28,31,35,38),0),51)
        self.assertEqual(maximum_mp((28,31,35,38),4),68)
        self.assertEqual(maximum_mp((28,31,35,38),10),5)
        with tempfile.TemporaryDirectory() as folder:
            store=CharacterStore(Path(folder)/'normalized.sqlite3')
            appearance=list(APPEARANCE);appearance[:4]=[99]*4
            created=store.create(0,'Normalized',appearance)
            self.assertEqual((created['base_levels'],created['hp']),((87,87,88,88),352))


class SoulStoreTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'skill.sqlite3'
        self.store=CharacterStore(self.path)
        self.character=self.store.create(0,'SoulStore',APPEARANCE)
        self.character=self.store.claim_grant(self.character['id'])

    def rows(self):
        with self.store.connect() as db:
            return tuple(tuple(tuple(row) for row in db.execute(f'SELECT * FROM {name} ORDER BY rowid'))
                         for name in ('characters','knowledge_progress','base_stat_progress',
                                      'ability_effects','items','quest_progress'))

    def test_cast_once_expiry_generation_and_current_stats(self):
        c=self.character;self.assertEqual((c['mp'],c['max_mp']), (51,51))
        before=self.rows();revision=c['revision']
        cast,generation,hp_clamped=self.store.cast_cat(c['id'],revision,1_000_000)
        self.assertEqual((generation,hp_clamped,cast['mp'],cast['knowledge_xp'][14]),
                         (1,False,36,110))
        self.assertEqual(cast['revision'],revision+1)
        self.assertEqual(cast['active_effects'][0]['expires_at_epoch_ms'],1_030_000)
        with self.assertRaises(SaveError): self.store.cast_cat(c['id'],cast['revision'],1_000_001)
        self.assertNotEqual(self.rows(),before)
        unchanged=self.rows()
        with self.assertRaises(SaveError): self.store.cast_cat(c['id'],revision,1_000_001)
        self.assertEqual(self.rows(),unchanged)
        active,expired=self.store.expire_cat(c['id'],cast['revision'],1_029_999)
        self.assertIsNone(expired)
        self.assertEqual(active['revision'],cast['revision'])
        expired_state,expired=self.store.expire_cat(c['id'],cast['revision'],1_030_000)
        self.assertEqual(expired,1)
        self.assertEqual(expired_state['active_effects'],[])
        next_cast,next_generation,_=self.store.cast_cat(c['id'],expired_state['revision'],1_030_001)
        self.assertEqual((next_generation,next_cast['mp'],next_cast['knowledge_xp'][14]),
                         (2,21,120))

    def test_growth_and_sql_rollback(self):
        c=self.character
        with self.store.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=160 WHERE owner_id=? AND knowledge_id=14',
                       (c['id'],))
        c=self.store.get(0)
        before=self.rows()
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_soul BEFORE UPDATE ON knowledge_progress WHEN NEW.knowledge_id=14 BEGIN SELECT RAISE(ABORT,'soul'); END")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.cast_cat(c['id'],c['revision'],1_000_000)
        finally:
            with self.store.connect() as db: db.execute('DROP TRIGGER abort_soul')
        self.assertEqual(self.rows(),before)
        updated,_,_=self.store.cast_cat(c['id'],c['revision'],1_000_000)
        self.assertEqual(updated['knowledge_xp'][14],170)
        self.assertEqual(updated['base_points'],(29,31,39,43))
        self.assertEqual(updated['base_levels'],(15,16,18,19))
        self.assertEqual((updated['max_mp'],updated['mp']), (54,36))
        self.store.save(updated)
        self.assertEqual(self.store.get(0)['base_points'],(29,31,39,43))

    def test_active_full_with_food_buckler_and_empty_preview(self):
        c=self.character
        with self.store.connect() as db:
            meat=self.store._allocate_wire_id(db)
            buckler=self.store._allocate_wire_id(db)
            db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                VALUES(?,?,135,1,0,2,0)''',(meat,c['id']))
            db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,
                container,slot,color,origin_key) VALUES(?,?,113,1,1,17,5,?)''',
                (buckler,c['id'],BUCKLER_GRANT_KEY))
        c=self.store.get(0)
        active,_,_=self.store.cast_cat(c['id'],c['revision'],1_000_000)
        probe=runpy.run_path(str(ROOT/'inspection/astra-first-skill/probe_skill_integration.py'))
        native,_=probe['prepared'](active)
        self.assertEqual(native.state()['effect_count'],1)
        self.assertEqual(native.numeric_state()['dex'],21)
        self.assertEqual(native.write_actor(),serialize_player(active))
        preview=serialize_player(active,preview=True)
        preview_native=probe['SkillCodec']();preview_native.construct();preview_native.read_into(preview)
        self.assertEqual(preview_native.state()['effect_count'],0)
        self.assertEqual(preview_native.write_actor(),preview)

    def test_four_concurrent_casts_commit_once(self):
        c=self.character
        def attempt(_):
            try: return self.store.cast_cat(c['id'],c['revision'],1_000_000)[1]
            except SaveError: return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(attempt,range(4)))
        self.assertEqual(results.count(1),1)
        self.assertEqual(results.count(None),3)
        saved=self.store.get(0)
        self.assertEqual((saved['mp'],saved['knowledge_xp'][14],saved['revision']),
                         (36,110,c['revision']+1))

    def test_race_caps_low_mp_and_dynamic_stamina_heal(self):
        low=list(APPEARANCE);low[10]=10
        monster=self.store.create(1,'LowMana',low)
        self.assertEqual((monster['mp'],monster['max_mp']),(5,5))
        with self.assertRaises(SaveError):
            self.store.cast_cat(monster['id'],monster['revision'],1_000_000)
        self.assertEqual(self.store.heal_resources(monster['id'],monster['revision'])['mp'],5)
        undefined=list(APPEARANCE);undefined[10]=11
        legacy=self.store.create(2,'UndefinedRace',undefined)
        with self.assertRaises(SaveError):
            self.store.cast_cat(legacy['id'],legacy['revision'],1_000_000)
        self.assertEqual(self.store.get(2)['appearance'][10],11)
        for slot,race,cap in ((3,0,50),(4,6,100)):
            appearance=list(APPEARANCE);appearance[10]=race
            created=self.store.create(slot,f'Cap{race}',appearance)
            with self.store.connect() as db:
                db.execute('UPDATE knowledge_progress SET experience=? WHERE owner_id=? AND knowledge_id=14',
                           (EXPERIENCE[cap]-5,created['id']))
            created=self.store.get(slot)
            result,_,_=self.store.cast_cat(created['id'],created['revision'],1_000_000)
            self.assertEqual(result['knowledge_xp'][14],EXPERIENCE[cap])
        c=self.store.get(0)
        with self.store.connect() as db:
            db.execute('UPDATE base_stat_progress SET sta_points=? WHERE owner_id=?',
                       (POINTS[19],c['id']))
            db.execute('UPDATE characters SET hp=20 WHERE id=?',(c['id'],))
        c=self.store.get(0)
        healed=self.store.heal_resources(c['id'],c['revision'])
        self.assertEqual((healed['hp'],healed['mp']),(76,51))

    def test_buckler_and_cat_training_guard_combinations(self):
        for slot,buckler,cat,expected in ((0,False,False,3),(1,True,False,2),
                                           (2,False,True,2),(3,True,True,1)):
            with self.subTest(buckler=buckler,cat=cat):
                if slot==0: c=self.character
                else:
                    c=self.store.create(slot,f'Guard{slot}',APPEARANCE)
                    c=self.store.claim_grant(c['id'])
                if buckler:
                    with self.store.connect() as db:
                        wire_id=self.store._allocate_wire_id(db)
                        db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,
                            container,slot,color,origin_key) VALUES(?,?,113,1,1,17,5,?)''',
                            (wire_id,c['id'],BUCKLER_GRANT_KEY))
                    c=self.store.get(slot)
                if cat:
                    c,_,_=self.store.cast_cat(c['id'],c['revision'],1_000_000)
                target=next(row for row in self.store.ensure_encounters(c['id'],'K07')
                            if row['state']=='alive')
                updated,_,_,_,_=self.store.resolve_attack(c['id'],c['revision'],target['wire_id'],
                                                           target['revision'],1_000_001)
                self.assertEqual(c['hp']-updated['hp'],expected)

    def test_clock_rollback_expires_without_extending_old_generation(self):
        c=self.character
        cast,_,_=self.store.cast_cat(c['id'],c['revision'],1_000_000)
        touched,generation=self.store.expire_cat(c['id'],cast['revision'],1_005_000)
        self.assertIsNone(generation)
        rolled,generation=self.store.expire_cat(c['id'],touched['revision'],1_004_000)
        self.assertEqual(generation,1)
        self.assertEqual(rolled['active_effects'],[])
        with self.assertRaises(SaveError):
            self.store.cast_cat(c['id'],rolled['revision'],1_004_000)
        renewed,new_generation,_=self.store.cast_cat(c['id'],rolled['revision'],1_005_001)
        self.assertEqual(new_generation,2)
        self.assertEqual(renewed['active_effects'][0]['expires_at_epoch_ms'],1_035_001)

    def test_frozen_v5_migration_backup_and_abort(self):
        archive=ROOT/'tests/fixtures/schema-v5.zip'
        with tempfile.TemporaryDirectory() as folder,zipfile.ZipFile(archive) as source:
            old_root=Path(folder)/'old';old_file=old_root/'tools/character_store.py'
            old_file.parent.mkdir(parents=True)
            old_file.write_bytes(source.read('tools/character_store.py'))
            data=old_root/'tools/data/starter-items.json';data.parent.mkdir(parents=True)
            data.write_bytes(source.read('tools/data/starter-items.json'))
            old_class=runpy.run_path(str(old_file))['CharacterStore']
            old_path=Path(folder)/'legacy.sqlite3'
            old=old_class(old_path)
            legacy=old.create(0,'LegacySoul',APPEARANCE)
            legacy=old.claim_grant(legacy['id'])
            npc=next(row['wire_id'] for row in old.ensure_npcs(legacy['id'],'K07')
                     if row['npc_key']=='K07/instructor')
            old.accept_quest(legacy['id'],legacy['revision'],npc)
            failed_path=Path(folder)/'legacy-abort.sqlite3'
            failed=old_class(failed_path)
            failed.create(0,'LegacyAbort',APPEARANCE)
            with patch.object(CharacterStore,'_seed_progress',
                              side_effect=sqlite3.IntegrityError('injected migration failure')):
                with self.assertRaises(sqlite3.IntegrityError): CharacterStore(failed_path)
            with failed.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],5)
                self.assertNotIn('mp',[row['name'] for row in db.execute('PRAGMA table_info(characters)')])
                self.assertNotIn('base_stat_progress',
                                 {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")})
            with old.connect() as db:
                before={name:db.execute(f'SELECT * FROM {name} ORDER BY rowid').fetchall()
                        for name in ('characters','items','quest_progress','inventory_grants')}
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],5)
            migrated=CharacterStore(old_path)
            saved=migrated.get(0)
            self.assertEqual((saved['mp'],saved['max_mp'],saved['knowledge_xp'][14]),(51,51,100))
            self.assertEqual(saved['base_points'],(28,31,35,38))
            with migrated.connect() as db:
                for name,rows in before.items():
                    after=db.execute(f'SELECT * FROM {name} ORDER BY rowid').fetchall()
                    if name=='characters':
                        self.assertEqual([tuple(row) for row in rows],
                                         [tuple(row)[:-1] for row in after])
                    else:self.assertEqual([tuple(row) for row in rows],[tuple(row) for row in after])
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],7)
            backup=next((old_path.parent/'backups').glob('*.sqlite3'))
            with closing(sqlite3.connect(backup)) as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],5)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(CharacterStore(old_path).get(0)['base_points'],saved['base_points'])


class SoulWorldTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=CharacterStore(Path(temp.name)/'world.sqlite3')
        c=self.store.create(0,'WorldSoul',APPEARANCE)
        c=self.store.claim_grant(c['id'])
        self.now=0.;self.sent=[];self.logs=[]
        self.world=LocalWorld(c,self.store,self.sent.append,self.logs.append,
                              clock=lambda:self.now,wall_clock=lambda:1000+self.now,
                              native_dialogue=True)
        self.world.enter();self.world.packet(0x370,READY);self.sent.clear()

    def test_native_action_live_expiry_and_original_full_parity(self):
        probe=runpy.run_path(str(ROOT/'inspection/astra-first-skill/probe_skill_integration.py'))
        c,_=probe['prepared'](self.world.character)
        self.assertEqual(c.write_actor(),serialize_player(self.world.character))
        self.world.packet(0x231,cat_action())
        self.assertEqual(self.world.character['knowledge_xp'][14],110)
        expected=(cat_effect(self.world.player_id,0x1c)+
                  soul_experience(self.world.player_id,110)+mana(self.world.player_id,36))
        self.assertEqual(self.sent[0][15:],expected)

        def native_dispatch(wire):
            payload=wire[9:]
            c.uc.mem_write(probe['BUF'],payload)
            c.put(probe['ARC']+0x14,1)
            c.put(probe['ARC']+0x24,probe['BUF'])
            c.put(probe['ARC']+0x28,probe['BUF']+len(payload))
            c.call(0x437350,0x58cc88,[probe['ARC'],0x1203])
            self.assertEqual(c.get(probe['ARC']+0x24),probe['BUF']+len(payload))

        native_dispatch(self.sent[0])
        self.assertEqual((c.numeric_state()['dex'],c.numeric_state()['mp'],
                          c.numeric_state()['soul_xp']),(21,36,110))
        self.assertEqual(c.write_actor(),serialize_player(self.world.character))
        self.now=31.;self.sent.clear();self.world.tick()
        self.assertEqual(self.sent[0][15:],cat_effect(self.world.player_id,0x1d))
        native_dispatch(self.sent[0])
        self.assertEqual(c.numeric_state()['dex'],16)
        self.assertEqual(c.write_actor(),serialize_player(self.world.character))

    def test_growth_59_then_final_mp_and_hp_native_clamp(self):
        with self.store.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=160 WHERE owner_id=? AND knowledge_id=14',
                       (self.world.character['id'],))
            db.execute('UPDATE characters SET hp=90,revision=revision+1 WHERE id=?',
                       (self.world.character['id'],))
        self.world.publish(self.store.get(0))
        probe=runpy.run_path(str(ROOT/'inspection/astra-first-skill/probe_skill_integration.py'))
        c,_=probe['prepared'](self.world.character)

        def dispatch(wire):
            payload=wire[9:]
            c.uc.mem_write(probe['BUF'],payload)
            c.put(probe['ARC']+0x14,1);c.put(probe['ARC']+0x24,probe['BUF'])
            c.put(probe['ARC']+0x28,probe['BUF']+len(payload))
            c.call(0x437350,0x58cc88,[probe['ARC'],0x1203])
            self.assertEqual(c.get(probe['ARC']+0x24),probe['BUF']+len(payload))

        self.world.packet(0x231,cat_action())
        expected=(cat_effect(self.world.player_id,0x1c)+
                  soul_experience(self.world.player_id,170)+mana(self.world.player_id,36)+
                  health(self.world.player_id,76))
        self.assertEqual(self.sent[0][15:],expected)
        dispatch(self.sent[0])
        self.assertEqual((c.numeric_state()['maximum_mp'],c.numeric_state()['mp']), (54,36))
        self.assertEqual(struct.unpack('<H',c.uc.mem_read(c.actor+0x66,2))[0],76)
        self.assertEqual(c.write_actor(),serialize_player(self.world.character))
        self.sent.clear();self.world.command('!heal')
        self.assertEqual(self.world.character['hp'],76)
        dispatch(self.sent[0])
        self.assertEqual(struct.unpack('<H',c.uc.mem_read(c.actor+0x66,2))[0],76)
        self.assertEqual(c.numeric_state()['mp'],54)
        self.assertEqual(c.write_actor(),serialize_player(self.world.character))

    def test_invalid_actions_held_and_menu_keep_database_unchanged(self):
        before=self.store.get(0)
        for action in (cat_action(mode=1),cat_action(args=((7,1271),)),
                       cat_action(args=((5,1270),)),cat_action(path=((4208,3696),)),
                       cat_action(args=((7,1270),(7,1270)))):
            with self.subTest(action=action.hex()):
                self.world.packet(0x231,action)
                self.assertEqual(self.store.get(0),before)
        self.world.held_item={'definition_id':113}
        self.world.packet(0x231,cat_action())
        self.assertEqual(self.store.get(0),before)
        self.world.held_item=None
        instructor=next(row['wire_id'] for row in self.world.npc_rows
                        if row['npc_key']=='K07/instructor')
        self.world.open_native(instructor)
        self.world.packet(0x231,cat_action())
        self.assertEqual(self.store.get(0),before)

    def test_ready_expiry_home_and_menu_token_staleness(self):
        self.world.packet(0x231,cat_action())
        generation=self.world.client_effects[CAT_ABILITY]
        epoch=self.world.player_epoch
        self.sent.clear();self.world.command('!home')
        self.assertEqual(self.world.player_epoch,epoch)
        self.assertEqual(self.world.client_effects[CAT_ABILITY],generation)
        self.sent.clear();self.world.command('!travel K08')
        self.assertEqual(self.world.player_epoch,epoch+1)
        self.assertEqual(self.world.pending_population_effects[CAT_ABILITY],generation)
        self.now=31.
        self.world.packet(0x370,READY)
        self.assertEqual(self.world.character['map'],'K08')
        self.assertEqual(self.world.client_effects,{})
        self.assertTrue(any(wire[15:]==cat_effect(self.world.player_id,0x1d)
                            for wire in self.sent if len(wire)>=15))
        count=len(self.sent)
        self.world.packet(0x370,READY)
        self.assertEqual(len(self.sent),count)

        # Return to K07, issue an instructor token, then let resource healing
        # change the authoritative revision before the old callback arrives.
        self.world.command('!travel K07');self.world.packet(0x370,READY)
        instructor=next(row['wire_id'] for row in self.world.npc_rows
                        if row['npc_key']=='K07/instructor')
        self.world.open_native(instructor)
        self.sent.clear();self.world.packet(0x226,body_request('임무 수락'))
        token=token_from_body(self.sent[0])
        self.world.command('!heal')
        self.world.packet(0x242,intent_request(token))
        self.assertIsNone(self.store.quest_status(self.world.character['id'])[0])

    def test_duplicate_ready_expiry_removes_native_before_recast(self):
        probe=runpy.run_path(str(ROOT/'inspection/astra-first-skill/probe_skill_integration.py'))
        native,_=probe['prepared'](self.world.character)

        def dispatch(wire):
            payload=wire[9:]
            native.uc.mem_write(probe['BUF'],payload)
            native.put(probe['ARC']+0x14,1)
            native.put(probe['ARC']+0x24,probe['BUF'])
            native.put(probe['ARC']+0x28,probe['BUF']+len(payload))
            native.call(0x437350,0x58cc88,[probe['ARC'],0x1203])
            self.assertEqual(native.get(probe['ARC']+0x24),probe['BUF']+len(payload))

        self.world.packet(0x231,cat_action());dispatch(self.sent[0])
        self.assertEqual((native.numeric_state()['dex'],native.state()['effect_count']),(21,1))
        self.now=31.;self.sent.clear()
        self.world.packet(0x370,READY);self.world.tick()
        removals=[wire for wire in self.sent
                  if wire[15:]==cat_effect(self.world.player_id,0x1d)]
        self.assertEqual(len(removals),1)
        self.assertEqual(self.world.client_effects,{})
        self.assertEqual(self.store.get(0)['active_effects'],[])
        dispatch(removals[0])
        self.assertEqual((native.numeric_state()['dex'],native.state()['effect_count']),(16,0))
        self.sent.clear();self.world.packet(0x370,READY)
        self.assertEqual(self.sent,[])
        self.world.packet(0x231,cat_action());dispatch(self.sent[0])
        self.assertEqual((native.numeric_state()['dex'],native.state()['effect_count']),(21,1))
        self.assertEqual(native.write_actor(),serialize_player(self.world.character))

    def test_monotonic_limit_survives_travel_and_fresh_population(self):
        self.world.wall_clock=lambda:1000.
        self.world.packet(0x231,cat_action())
        self.assertEqual(self.world.effect_deadline,30.)
        self.world.command('!travel K08')
        self.assertEqual(self.world.effect_deadline,30.)
        self.now=31.;self.sent.clear();self.world.packet(0x370,READY)
        self.assertEqual(self.world.character['map'],'K08')
        self.assertEqual(self.store.get(0)['active_effects'],[])
        self.assertEqual(self.world.client_effects,{})
        self.assertIsNone(self.world.effect_deadline)
        self.assertEqual(sum(wire[15:]==cat_effect(self.world.player_id,0x1d)
                             for wire in self.sent),1)
        self.sent.clear();self.world.packet(0x370,READY)
        self.assertEqual(self.sent,[])

        # A new connection establishes its one monotonic limit when preparing
        # the fresh actor, even if its wall clock stops before READY.
        self.now=0.
        c=self.store.get(0)
        cast,_,_=self.store.cast_cat(c['id'],c['revision'],1_000_000)
        sent=[]
        fresh=LocalWorld(cast,self.store,sent.append,self.logs.append,
                         clock=lambda:self.now,wall_clock=lambda:1000.)
        fresh.enter()
        self.assertEqual(fresh.effect_deadline,30.)
        self.now=31.;sent.clear();fresh.packet(0x370,READY)
        self.assertEqual(self.store.get(0)['active_effects'],[])
        self.assertEqual(fresh.client_effects,{})
        self.assertEqual(sum(wire[15:]==cat_effect(fresh.player_id,0x1d)
                             for wire in sent),1)

    def test_monotonic_limit_survives_combat_return_population(self):
        self.world.wall_clock=lambda:1000.
        self.world.packet(0x231,cat_action())
        generation=self.world.client_effects[CAT_ABILITY]
        self.world.commit(dict(self.world.character,hp=1))
        target=next(row for row in self.world.targets.values()
                    if row['definition_id']==205)
        self.world.attack(target['wire_id'])
        self.assertEqual(self.world.pending['kind'],'committed_return')
        self.assertEqual(self.world.pending_population_effects[CAT_ABILITY],generation)
        self.assertEqual(self.world.effect_deadline,30.)
        self.now=31.;self.sent.clear();self.world.packet(0x370,READY)
        self.assertEqual(self.store.get(0)['active_effects'],[])
        self.assertEqual(self.world.client_effects,{})
        self.assertIsNone(self.world.effect_deadline)
        self.assertEqual(sum(wire[15:]==cat_effect(self.world.player_id,0x1d)
                             for wire in self.sent),1)

    def test_held_buckler_does_not_delay_effect_expiry(self):
        self.world.packet(0x231,cat_action())
        self.world.held_item={'definition_id':113}
        self.now=31.;self.sent.clear();self.world.tick()
        self.assertEqual(self.world.client_effects,{})
        self.assertEqual(self.sent[0][15:],cat_effect(self.world.player_id,0x1d))

    def test_auto_hp_and_explicit_heal_keep_mp_policy(self):
        self.world.packet(0x231,cat_action())
        self.world.commit(dict(self.world.character,hp=40))
        self.now=11.;self.world.tick()
        self.assertEqual((self.world.character['hp'],self.world.character['mp']),(45,36))
        self.world.command('!heal')
        self.assertEqual((self.world.character['hp'],self.world.character['mp']),(72,51))
        self.assertEqual(len(self.world.character['active_effects']),1)


class SoulTcpTests(unittest.TestCase):
    @staticmethod
    def start(path,handler=None):
        server=create_server(port=0,logger=lambda _line:None,save_path=path)
        if handler is not None: server.RequestHandlerClass=handler
        return server

    @staticmethod
    def stop(server,sock):
        if sock is not None: sock.close()
        server.shutdown();server.server_close()

    @staticmethod
    def enter(server,expect_entry=True):
        sock=socket.create_connection(server.server_address,timeout=3)
        receive_wire(sock)
        sock.sendall(LOGIN_WIRE);receive_wire(sock)
        sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
        if expect_entry:
            entry=receive_wire(sock);receive_wire(sock)
            sock.sendall(frame(b'#',READY))
            return sock,entry
        return sock,None

    @staticmethod
    def drain_eof(sock):
        chunks=[]
        while True:
            data=sock.recv(65536)
            if not data:return b''.join(chunks)
            chunks.append(data)

    def test_cast_and_expiry_send_failures_recover_from_committed_db(self):
        for phase in ('cast','expiry'):
            for mode in ('first','partial','post'):
                with self.subTest(phase=phase,mode=mode),tempfile.TemporaryDirectory() as folder:
                    path=Path(folder)/'tcp.sqlite3'
                    store=CharacterStore(path)
                    c=store.create(0,'TcpSoul',APPEARANCE)
                    c=store.claim_grant(c['id'])

                    class FailingHandler(Handler):
                        def game_packet(self,payload):
                            is_cast=payload==cat_action()
                            if is_cast and phase=='cast' and self.world is not None:
                                original=self.world.send
                                def fail(wire):
                                    if mode=='partial': self.request.sendall(wire[:7])
                                    elif mode=='post': original(wire)
                                    raise OSError('injected cast response failure')
                                self.world.send=fail
                            result=super().game_packet(payload)
                            if is_cast and phase=='expiry' and self.world is not None:
                                self.world.effect_deadline=self.world.clock()-1
                                original=self.world.send
                                def fail(wire):
                                    if mode=='partial': self.request.sendall(wire[:7])
                                    elif mode=='post': original(wire)
                                    raise OSError('injected expiry response failure')
                                self.world.send=fail
                            return result

                    server=self.start(path,FailingHandler);sock=None
                    try:
                        sock,_=self.enter(server)
                        sock.sendall(frame(b'#',cat_action()))
                        self.drain_eof(sock)
                    finally:self.stop(server,sock)
                    saved=store.get(0)
                    self.assertEqual((saved['mp'],saved['knowledge_xp'][14]),(36,110))
                    self.assertEqual(bool(saved['active_effects']),phase=='cast')
                    server=self.start(path);sock=None
                    try:
                        sock,entry=self.enter(server)
                        self.assertIn(serialize_player(store.get(0)),entry)
                    finally:self.stop(server,sock)

    def test_duplicate_ready_remove_send_failures_reenter_without_effect(self):
        for mode in ('first','partial','post'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'ready-failure.sqlite3'
                store=CharacterStore(path)
                c=store.create(0,'ReadyFailure',APPEARANCE)
                store.claim_grant(c['id'])

                class FailingHandler(Handler):
                    def game_packet(self,payload):
                        if (payload==READY and self.world is not None and
                                self.world.client_effects.get(CAT_ABILITY)):
                            self.world.effect_deadline=self.world.clock()-1
                            original=self.world.send
                            removal=cat_effect(self.world.player_id,0x1d)

                            def fail(wire):
                                if wire[15:]==removal:
                                    if mode=='partial': self.request.sendall(wire[:7])
                                    elif mode=='post': original(wire)
                                    raise OSError('injected READY removal failure')
                                return original(wire)

                            self.world.send=fail
                        return super().game_packet(payload)

                server=self.start(path,FailingHandler);sock=None
                try:
                    sock,_=self.enter(server)
                    sock.sendall(frame(b'#',cat_action()))
                    sock.sendall(frame(b'#',READY))
                    self.drain_eof(sock)
                finally:self.stop(server,sock)
                saved=store.get(0)
                self.assertEqual((saved['mp'],saved['knowledge_xp'][14]),(36,110))
                self.assertEqual(saved['active_effects'],[])
                server=self.start(path);sock=None
                try:
                    sock,entry=self.enter(server)
                    self.assertIn(serialize_player(store.get(0)),entry)
                finally:self.stop(server,sock)

    def test_population_send_failures_keep_effect_for_new_actor(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'population.sqlite3'
            store=CharacterStore(path)
            c=store.create(0,'PopulationSoul',APPEARANCE)
            c=store.claim_grant(c['id'])
            store.cast_cat(c['id'],c['revision'],1_000_000)
            # The direct service used a synthetic clock. Shift the same
            # 30-second generation to current wall time for TCP entry.
            import time
            now_ms=int(time.time()*1000)
            with store.connect() as db:
                db.execute('''UPDATE ability_effects SET cast_at_epoch_ms=?,
                    expires_at_epoch_ms=?,last_seen_epoch_ms=?''',
                    (now_ms,now_ms+30000,now_ms))

            for mode in ('first','partial','post'):
                with self.subTest(mode=mode):
                    class FailingRequest:
                        def __init__(self,sock):self.sock=sock
                        def __getattr__(self,name):return getattr(self.sock,name)
                        def sendall(self,wire):
                            if (len(wire)>=9 and wire[:1]==b'#' and
                                    struct.unpack_from('<I',wire,5)[0]==0x1204):
                                if mode=='partial':self.sock.sendall(wire[:7])
                                elif mode=='post':self.sock.sendall(wire)
                                raise OSError('injected population failure')
                            return self.sock.sendall(wire)

                    class FailingHandler(Handler):
                        def setup(self):
                            super().setup()
                            self.request=FailingRequest(self.request)

                    server=self.start(path,FailingHandler);sock=None
                    try:
                        sock,_=self.enter(server,expect_entry=False)
                        self.drain_eof(sock)
                    finally:self.stop(server,sock)
                    self.assertEqual(len(store.get(0)['active_effects']),1)
                    server=self.start(path);sock=None
                    try:
                        sock,entry=self.enter(server)
                        self.assertIn(serialize_player(store.get(0)),entry)
                    finally:self.stop(server,sock)


if __name__=='__main__': unittest.main(verbosity=2)
