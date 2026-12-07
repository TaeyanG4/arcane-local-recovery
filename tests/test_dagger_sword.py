"""Version 1.1.0: original growth codecs independent of installed patch layers."""
import json
import sqlite3
import socket
import struct
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from arcane.character_store import (CharacterStore,SaveError,QUEST_KEY,DAGGER_ID,DAGGER_GRANT_KEY,
                             BUCKLER_ID,ITEM_ID_LIMIT)
from arcane.local_world import LocalWorld
from arcane.local_probe import Handler,create_server
from arcane.arcane_protocol import frame
from test_local_login import LOGIN_WIRE,receive_wire
from arcane.skill_rules import (POINTS,EXPERIENCE,advance_sword,grow_sword_once,sword_cap,
                         initial_points,stat_levels)
from test_local_world import APPEARANCE,target_action
from test_native_menu import READY,body_request,intent_request,token_from_body
from test_buckler_equipment import pickup,place,probe_equipment
from native_codec import NativeCodec,OBJ,ARC,BUF
from arcane.world_protocol import (serialize_player,equipment_item_body,UNASSIGNED_ID,live_item_add,
                            event,batch,sword_experience,health,mana)

ROOT=Path(__file__).resolve().parents[1]


class DaggerSwordTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'dagger.sqlite3'
        self.store=CharacterStore(self.path)
        c=self.store.create(0,'Dagger',APPEARANCE)
        self.sent=[];self.now=0.0
        self.world=LocalWorld(c,self.store,self.sent.append,lambda _:None,
                              clock=lambda:self.now,wall_clock=lambda:1000+self.now)
        self.world.enter();self.world.packet(0x370,READY)
        self.npc=next(row['wire_id'] for row in self.world.npc_rows if row['npc_key']=='K07/instructor')

    def rows(self):
        with self.store.connect() as db:
            names=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {name:tuple(tuple(row) for row in db.execute(f'SELECT * FROM "{name}" ORDER BY rowid'))
                    for name in names}

    def complete(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?,?,?)',
                       (self.world.character['id'],QUEST_KEY,'completed'))

    def refresh(self):
        self.world.publish(self.store.get(0))

    def grant(self,equipped=False,buckler=False):
        self.complete();c=self.world.character
        c,item=self.store.claim_dagger(c['id'],c['revision'],self.npc)
        if equipped:c=self.store.move_item(c['id'],c['revision'],item['wire_id'],(0,item['slot']),(1,16))
        if buckler:
            c,shield=self.store.claim_buckler(c['id'],c['revision'],self.npc)
            c=self.store.move_item(c['id'],c['revision'],shield['wire_id'],(0,shield['slot']),(1,17))
        self.world.publish(c)
        return next(row for row in c['items'] if row['definition_id']==DAGGER_ID)

    def test_reward_native_command_order_and_one_time_receipt(self):
        before=self.rows()
        with self.assertRaises(SaveError):self.store.claim_dagger(self.world.character['id'],0,self.npc)
        self.assertEqual(self.rows(),before)
        self.complete();self.world.command('!talk 조교');self.world.command('!quest dagger')
        self.assertTrue(self.store.dagger_reward_claimed(self.world.character['id']))
        self.assertFalse(self.store.buckler_reward_claimed(self.world.character['id']))
        item=next(row for row in self.world.character['items'] if row['definition_id']==50)
        self.assertEqual((item['container'],item['color'],item['quantity'],item['origin_key']),(0,5,1,DAGGER_GRANT_KEY))
        before=self.rows();self.world.command('!quest dagger');self.assertEqual(self.rows(),before)
        self.world.command('!quest reward')
        self.assertTrue(self.store.buckler_reward_claimed(self.world.character['id']))
        self.assertEqual(CharacterStore(self.path).get(0),self.world.character)

    def test_grant_failure_full_bag_unknown_race_and_concurrent_claim(self):
        self.complete();owner=self.world.character['id']
        for trigger in ('BEFORE INSERT ON items WHEN NEW.definition_id=50',
                        'BEFORE INSERT ON inventory_grants', 'BEFORE UPDATE ON item_allocator',
                        'BEFORE UPDATE ON characters'):
            with self.subTest(trigger=trigger):
                with self.store.connect() as db:
                    db.execute(f"CREATE TRIGGER abort_grant {trigger} BEGIN SELECT RAISE(ABORT,'dagger'); END")
                before=self.rows()
                with self.assertRaises(sqlite3.IntegrityError):self.store.claim_dagger(owner,0,self.npc)
                self.assertEqual(self.rows(),before)
                with self.store.connect() as db:db.execute('DROP TRIGGER abort_grant')
        baseline=self.path.read_bytes()
        for case in ('full','unknown11','unknown255','allocator','remote','stale'):
            with self.subTest(case=case):
                with self.store.connect() as db:
                    if case=='full':
                        for slot in range(1,42):
                            wire=self.store._allocate_wire_id(db)
                            db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot)
                                VALUES(?,?,135,1,0,?)''',(wire,owner,slot))
                    elif case.startswith('unknown'):
                        a=list(APPEARANCE);a[10]=int(case[7:])
                        db.execute('UPDATE characters SET appearance=? WHERE id=?',(json.dumps(a),owner))
                    elif case=='allocator':db.execute('UPDATE item_allocator SET next_item_id=?',(ITEM_ID_LIMIT+1,))
                    elif case=='remote':db.execute('UPDATE characters SET x=1000 WHERE id=?',(owner,))
                    elif case=='stale':db.execute('UPDATE characters SET revision=revision+1 WHERE id=?',(owner,))
                before=self.rows()
                with self.assertRaises(SaveError):self.store.claim_dagger(owner,0,self.npc)
                self.assertEqual(self.rows(),before)
                self.path.write_bytes(baseline)
        def claim(_):
            try:self.store.claim_dagger(owner,0,self.npc);return True
            except SaveError:return False
        with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(claim,range(4)))
        self.assertEqual(results.count(True),1)
        self.assertEqual(sum(row['definition_id']==50 for row in self.store.get(0)['items']),1)

    def test_equip_requirements_current_stats_all_defined_races_and_sexes(self):
        item=self.grant();owner=item['owner_id']
        for race in range(11):
            for sex in (0,1):
                for strength,xp,valid in ((9,100,False),(10,99,False),(9,99,False),(10,100,True)):
                    with self.subTest(race=race,sex=sex,strength=strength,xp=xp):
                        a=list(APPEARANCE);a[10]=race;a[4]=sex
                        with self.store.connect() as db:
                            db.execute('UPDATE characters SET appearance=?,mp=5 WHERE id=?',(json.dumps(a),owner))
                            db.execute('UPDATE base_stat_progress SET str_points=? WHERE owner_id=?',(POINTS[strength],owner))
                            db.execute('UPDATE knowledge_progress SET experience=? WHERE owner_id=? AND knowledge_id=18',(xp,owner))
                        c=self.store.get(0);before=self.rows()
                        if valid:
                            c=self.store.move_item(owner,c['revision'],item['wire_id'],(0,item['slot']),(1,16))
                            self.store.move_item(owner,c['revision'],item['wire_id'],(1,16),(0,item['slot']))
                        else:
                            with self.assertRaises(SaveError):self.store.move_item(owner,c['revision'],item['wire_id'],(0,item['slot']),(1,16))
                            self.assertEqual(self.rows(),before)
        for race in (11,255):
            a=list(APPEARANCE);a[10]=race
            with self.store.connect() as db:db.execute('UPDATE characters SET appearance=? WHERE id=?',(json.dumps(a),owner))
            c=self.store.get(0);before=self.rows()
            with self.assertRaises(SaveError):self.store.move_item(owner,c['revision'],item['wire_id'],(0,item['slot']),(1,16))
            self.assertEqual(self.rows(),before)

    def test_growth_matches_frozen_native_boundaries_and_caps(self):
        evidence=json.loads((ROOT/'inspection/astra-dagger-sword-review/review-result.json').read_text(encoding='utf-8'))
        for case in evidence['growth']:
            with self.subTest(label=case['label']):
                self.assertEqual(grow_sword_once(tuple(map(int,case['before']['points']))),tuple(map(int,case['after']['points'])))
        for race in range(11):
            cap=sword_cap(race);self.assertEqual(cap,100 if race==3 else 50)
            self.assertEqual(advance_sword(EXPERIENCE[cap]-1,race),EXPERIENCE[cap])
            self.assertEqual(advance_sword(EXPERIENCE[cap],race),EXPERIENCE[cap])
            if cap==50:
                for xp in (63119,67217):self.assertEqual(advance_sword(xp,race),xp)
                with self.assertRaises(ValueError):advance_sword(67218,race)
            else:
                with self.assertRaises(ValueError):advance_sword(EXPERIENCE[100]+1,race)
        for xp in (-1,1.2,True):
            with self.assertRaises(ValueError):advance_sword(xp,0)

    def test_actual_close_attack_sword_growth_native_resources_and_restart(self):
        self.grant(True)
        from test_client_arrival import probe_native_path,movement_result
        movement=movement_result()
        for packet in map(bytes.fromhex,movement['outbound_hex']):
            self.world.packet(struct.unpack_from('<I',packet)[0],packet)
        arrived=tuple(self.store.get(0)[key] for key in ('x','y','z'))
        self.assertEqual(arrived,tuple(movement['final_position']))
        with self.store.connect() as db:db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
        self.refresh();before=dict(self.world.character);before['knowledge_xp']=list(before['knowledge_xp'])
        codec=probe_native_path.SkillCodec();actor=codec.construct();codec.read_into(serialize_player(before));codec.local_owner(before['object_id'])
        target=next(iter(self.world.targets.values()))
        raw=bytes.fromhex('310200007010700e0019014f01055981f0fa02190019')
        raw=raw.replace(struct.pack('<I',50000001),struct.pack('<I',target['wire_id']))
        self.sent.clear();self.world.packet(0x231,raw)
        after=self.store.get(0)
        self.assertEqual(tuple(after[key] for key in ('x','y','z')),arrived)
        self.assertEqual(after['knowledge_xp'][18],170)
        self.assertEqual(after['base_points'],grow_sword_once(before['base_points']))
        self.assertEqual(self.world.targets[target['wire_id']]['hp'],target['hp']-8)
        self.assertEqual(after['knowledge_xp'][:18],before['knowledge_xp'][:18])
        response=self.sent[0]
        xp=sword_experience(self.world.player_id,170)
        self.assertIn(xp+health(self.world.player_id,after['hp'])+mana(self.world.player_id,after['mp']),response)
        codec.dispatch(before['object_id'],[xp,health(before['object_id'],after['hp']),mana(before['object_id'],after['mp'])])
        self.assertEqual(codec.write_actor(),serialize_player(after))
        old=self.rows();self.world.packet(0x231,raw);self.assertEqual(self.rows(),old)
        self.assertEqual(CharacterStore(self.path).get(0),after)

    def test_held_dagger_and_shield_cancel_block_attacks_and_keep_source(self):
        self.grant(True,True)
        for definition in (50,113):
            item=next(row for row in self.world.character['items'] if row['definition_id']==definition)
            self.world.packet(0x23e,pickup(item,self.world.player_id))
            before=self.rows();self.world.command('!attack')
            self.world.packet(0x231,target_action(1,next(iter(self.world.targets))))
            self.assertEqual(self.rows(),before)
            self.sent.clear();self.world.cancel_map_drag()
            self.assertIn(event(self.world.player_id,0x0e,struct.pack('<IIBBBB',item['wire_id'],UNASSIGNED_ID,0,1,item['slot'],3)),self.sent[0])
            self.assertEqual(self.rows(),before)

    def test_attack_rollback_includes_growth_target_loot_and_timer(self):
        self.grant(True);owner=self.world.character['id']
        for lethal in (False,True):
            for trigger in ('BEFORE UPDATE ON knowledge_progress','BEFORE UPDATE ON base_stat_progress',
                            'BEFORE UPDATE ON encounters','BEFORE UPDATE ON characters',
                            *(['BEFORE INSERT ON kill_claims','BEFORE INSERT ON corpses'] if lethal else [])):
                with self.subTest(lethal=lethal,trigger=trigger):
                    target=next(row for row in self.world.targets.values() if row['definition_id']==205)
                    with self.store.connect() as db:
                        db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
                        db.execute('UPDATE encounters SET hp=? WHERE wire_id=?',(1 if lethal else 40,target['wire_id']))
                        db.execute(f"CREATE TRIGGER abort_hit {trigger} BEGIN SELECT RAISE(ABORT,'hit'); END")
                    self.refresh();before=self.rows();last_hit=self.world.last_hit
                    with self.assertRaises(sqlite3.IntegrityError):self.world.attack(target['wire_id'])
                    self.assertEqual(self.rows(),before);self.assertEqual(self.world.last_hit,last_hit)
                    with self.store.connect() as db:db.execute('DROP TRIGGER abort_hit')

    def test_bag_is_unarmed_plateau_preserved_invalid_equipped_rejected(self):
        item=self.grant();target=next(iter(self.world.targets.values()))
        self.world.attack(target['wire_id'])
        self.assertEqual(self.world.targets[target['wire_id']]['hp'],target['hp']-7)
        self.assertEqual(self.world.character['knowledge_xp'][18],100)
        c=self.world.character
        c=self.store.move_item(c['id'],c['revision'],item['wire_id'],(0,item['slot']),(1,16));self.world.publish(c)
        for xp in (63119,67217):
            with self.store.connect() as db:db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(xp,))
            self.refresh();points=self.world.character['base_points'];self.now+=1
            self.world.attack(target['wire_id'])
            self.assertEqual(self.world.character['knowledge_xp'][18],xp)
            self.assertEqual(self.world.character['base_points'],points)
        for xp in (99,67218):
            with self.store.connect() as db:db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=18',(xp,))
            self.refresh();before=self.rows();self.now+=1
            with self.assertRaises(SaveError):self.world.attack(target['wire_id'])
            self.assertEqual(self.rows(),before)

    def test_native_live_dagger_dual_equipment_cancel_and_full_parity(self):
        from unicorn import UC_HOOK_CODE
        from test_native_protocol import NativeProtocolTests
        self.complete();c=self.world.character
        c,shield=self.store.claim_buckler(c['id'],c['revision'],self.npc)
        c=self.store.move_item(c['id'],c['revision'],shield['wire_id'],(0,shield['slot']),(1,17))
        self.world.publish(c)
        codec,_,_,_,_,_,ui,bag,quick,eq=probe_equipment.fixture(serialize_player(c),'equipment',17,strict_cancel=True)
        codec.put(0x533510,c['object_id']);codec.reading=False
        for address in (0x468f70,0x468ad0):
            codec.uc.hook_add(UC_HOOK_CODE,lambda *_:codec.ret(0),begin=address,end=address)
        def deliver(blob):
            wire=blob[9:]
            codec.uc.mem_write(BUF,wire);codec.put(ARC+0x14,1)
            codec.put(ARC+0x24,BUF);codec.put(ARC+0x28,BUF+len(wire))
            codec.call(0x437350,0x58cc88,[ARC,0x1203])
            self.assertEqual(codec.get(ARC+0x24),BUF+len(wire))
        c,item=self.store.claim_dagger(c['id'],c['revision'],self.npc);self.world.publish(c)
        deliver(batch(c['object_id'],[live_item_add(c['object_id'],item)]))
        self.assertEqual(probe_equipment.native_player(codec),serialize_player(c))
        pointer=codec.get(bag+item['slot']*4)
        native=NativeCodec()
        for preview in (False,True):
            body=native.player({0x20:(5,2),0x22:(50,2),0x48:UNASSIGNED_ID if preview else item['wire_id'],
                0x9c:(1,2),0x9e:(5,1),0xa6:(65535,2),0xa8:(65535,2),0xa0:(65535,2),0xa4:(1,2)},address=0x46da20)
            self.assertEqual(len(body),43);self.assertEqual(body,equipment_item_body(item,preview))
        codec.put(ui+0x1800,pointer)
        self.sent.clear();self.world.packet(0x23e,pickup(item,self.world.player_id));deliver(self.sent[0])
        self.sent.clear();self.world.packet(0x232,place(item,1,16,1));deliver(self.sent[0])
        self.assertEqual(codec.call(0x47c590,OBJ),pointer)
        full=serialize_player(self.world.character)
        self.assertEqual(probe_equipment.native_player(codec),full)
        helper=NativeProtocolTests();helper.codec=NativeCodec()
        self.assertEqual(helper.native_character(self.world.character),full)
        for definition,slot in ((50,16),(113,17)):
            held=next(row for row in self.world.character['items'] if row['definition_id']==definition)
            ptr=codec.get(eq+slot*4);codec.put(ui+0x1800,ptr)
            self.sent.clear();self.world.packet(0x23e,pickup(held,self.world.player_id));deliver(self.sent[0])
            self.assertEqual(codec.call(0x47c590,OBJ)==pointer,definition!=50)
            self.sent.clear();self.world.cancel_map_drag();deliver(self.sent[0])
            self.assertEqual(codec.call(0x47c590,OBJ),pointer)
            self.assertTrue(all(codec.get(ui+offset)==0 for offset in (0x12e8,0x12f0,0x1800)))
            self.assertEqual(probe_equipment.native_player(codec),full)
            self.assertEqual(codec.call(0x4cca00,0x58cd28,[held['wire_id']]),ptr)

    def test_growth_reduces_hp_or_mp_cap_and_matches_live_native(self):
        from test_client_arrival import probe_native_path
        self.grant(True)
        for levels in ((80,80,100,90),(80,80,90,100)):
            points=[POINTS[level] for level in levels];points[0]=POINTS[81]-1
            with self.subTest(levels=levels),self.store.connect() as db:
                db.execute('UPDATE base_stat_progress SET str_points=?,dex_points=?,int_points=?,sta_points=?',points)
                db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
                db.execute('UPDATE characters SET hp=?,mp=?',(levels[3]*4,levels[2]*3))
                db.execute("UPDATE encounters SET hp=max_hp WHERE state='alive'")
            self.refresh();self.world.install_encounters(self.store.load_encounters(self.world.character['id'],'K07'))
            before=dict(self.world.character)
            codec=probe_native_path.SkillCodec();codec.construct();codec.read_into(serialize_player(before));codec.local_owner(before['object_id'])
            self.now+=1;self.world.attack(next(iter(self.world.targets)))
            after=self.store.get(0)
            self.assertEqual(after['base_points'],grow_sword_once(points))
            if levels[2]==100:self.assertEqual(after['mp'],297)
            else:self.assertEqual(after['hp'],396)
            codec.dispatch(before['object_id'],[sword_experience(before['object_id'],170),
                health(before['object_id'],after['hp']),mana(before['object_id'],after['mp'])])
            self.assertEqual(codec.write_actor(),serialize_player(after))

    def test_defeat_uses_grown_resources_without_duplicate_growth_event(self):
        self.grant(True)
        with self.store.connect() as db:
            db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
            db.execute('UPDATE characters SET hp=1')
        self.refresh();self.sent.clear();self.world.attack(next(iter(self.world.targets)))
        saved=self.store.get(0)
        self.assertEqual((saved['hp'],saved['knowledge_xp'][18],saved['battle_mode']),(38,170,0))
        self.assertEqual((saved['map'],saved['x'],saved['y']),('K07',4208,3696))
        self.assertIn(serialize_player(saved),self.sent[1])
        self.assertNotIn(sword_experience(saved['object_id'],170),b''.join(self.sent))
        self.world.packet(0x370,READY)
        self.assertEqual(self.store.get(0)['base_points'],saved['base_points'])

    def test_tcp_first_partial_response_failure_keeps_one_durable_hit(self):
        self.grant(True)
        with self.store.connect() as db:db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
        baseline=self.path.read_bytes()
        for mode in ('first','partial'):
            with self.subTest(mode=mode):
                self.path.write_bytes(baseline)
                target=next(iter(self.world.targets))
                server=create_server(port=0,logger=lambda _:None,save_path=self.path)
                class Failing(Handler):
                    def game_packet(handler,payload):
                        if handler.world is not None and struct.unpack_from('<I',payload)[0]==0x231:
                            def fail(wire):
                                if mode=='partial':handler.request.sendall(wire[:7])
                                raise OSError('injected dagger response loss')
                            handler.world.send=fail
                        return super().game_packet(payload)
                server.RequestHandlerClass=Failing
                sock=None
                try:
                    sock=socket.create_connection(server.server_address,timeout=3)
                    receive_wire(sock);sock.sendall(LOGIN_WIRE);receive_wire(sock)
                    sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)));receive_wire(sock);receive_wire(sock)
                    sock.sendall(frame(b'#',READY));sock.sendall(frame(b'#',target_action(1,target)))
                    while sock.recv(65536):pass
                finally:
                    if sock is not None:sock.close()
                    server.shutdown();server.server_close()

                saved=self.store.get(0)
                self.assertEqual(saved['knowledge_xp'][18],170)
                self.assertEqual(saved['base_points'],grow_sword_once(initial_points(APPEARANCE)))
                self.assertEqual(next(row for row in self.store.load_encounters(saved['id'],'K07') if row['wire_id']==target)['hp'],32)
                server=create_server(port=0,logger=lambda _:None,save_path=self.path)
                sock=None
                try:
                    sock=socket.create_connection(server.server_address,timeout=3)
                    receive_wire(sock);sock.sendall(LOGIN_WIRE);receive_wire(sock)
                    sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                    self.assertIn(serialize_player(saved),receive_wire(sock));receive_wire(sock)
                finally:
                    if sock is not None:sock.close()
                    server.shutdown();server.server_close()

    def test_guard_combinations_and_full_bag_kill_commit_sword_once(self):
        self.grant(True,True);baseline=self.path.read_bytes()
        for shield_on in (False,True):
            for cat_on in (False,True):
                with self.subTest(shield=shield_on,cat=cat_on):
                    self.path.write_bytes(baseline);c=self.store.get(0)
                    shield=next(row for row in c['items'] if row['definition_id']==113)
                    if not shield_on:c=self.store.move_item(c['id'],c['revision'],shield['wire_id'],(1,17),(0,1))
                    if cat_on:c,_,_=self.store.cast_cat(c['id'],c['revision'],1_000_000)
                    with self.store.connect() as db:db.execute('UPDATE characters SET hp=10')
                    self.now=0
                    world=LocalWorld(self.store.get(0),self.store,lambda _:None,lambda _:None,
                                     clock=lambda:self.now,wall_clock=lambda:1000+self.now)
                    world.enter();world.packet(0x370,READY)
                    target=next(row for row in world.targets.values() if row['definition_id']==205)
                    world.attack(target['wire_id'])
                    self.assertEqual(world.character['hp'],10-(3-int(shield_on)-int(cat_on)))
                    self.assertEqual(world.character['knowledge_xp'][18],110)
                    with self.store.connect() as db:
                        db.execute('UPDATE knowledge_progress SET experience=160 WHERE knowledge_id=18')
                        db.execute('UPDATE encounters SET hp=1 WHERE wire_id=?',(target['wire_id'],))
                        used={row[0] for row in db.execute('SELECT slot FROM items WHERE container=0')}
                        for slot in set(range(42))-used:
                            wire=self.store._allocate_wire_id(db)
                            db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot)
                                VALUES(?,?,135,1,0,?)''',(wire,c['id'],slot))
                    world.publish(self.store.get(0));self.now=1
                    world.attack(target['wire_id'])
                    self.assertEqual((world.character['kills'],world.character['experience'],world.character['knowledge_xp'][18]),(1,10,170))
                    with self.store.connect() as db:
                        self.assertEqual(tuple(db.execute('SELECT generation,loot_state FROM kill_claims').fetchone()),(1,'pending'))
                    self.now=2;world._tick_cat_effect()  # Account for normal effect clock bookkeeping.
                    before=self.rows();world.attack(target['wire_id']);self.assertEqual(self.rows(),before)

    def test_dagger_illegal_slots_and_save_failure_restore_held_source(self):
        item=self.grant();before=self.rows()
        for destination,slot,other,operation in ((1,17,UNASSIGNED_ID,0),(2,0,UNASSIGNED_ID,0),
                                                (1,16,123456,0),(1,16,UNASSIGNED_ID,1)):
            self.world.packet(0x23e,pickup(item,self.world.player_id))
            self.world.packet(0x232,place(item,destination,slot,1,other,operation))
            self.assertIsNone(self.world.held_item);self.assertEqual(self.rows(),before)
        for trigger in ('BEFORE UPDATE ON items','BEFORE UPDATE ON characters'):
            with self.store.connect() as db:db.execute(f"CREATE TRIGGER abort_move {trigger} BEGIN SELECT RAISE(ABORT,'move'); END")
            self.world.packet(0x23e,pickup(item,self.world.player_id))
            self.world.packet(0x232,place(item,1,16,1))
            self.assertIsNone(self.world.held_item);self.assertEqual(self.rows(),before)
            with self.store.connect() as db:db.execute('DROP TRIGGER abort_move')
        self.world.packet(0x23e,pickup(item,self.world.player_id))
        self.world.packet(0x232,place(item,1,16,1))
        item=next(row for row in self.world.character['items'] if row['definition_id']==50)
        with self.store.connect() as db:
            used={row[0] for row in db.execute('SELECT slot FROM items WHERE container=0')}
            for slot in set(range(42))-used:
                wire=self.store._allocate_wire_id(db)
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot)
                    VALUES(?,?,135,1,0,?)''',(wire,item['owner_id'],slot))
        self.refresh();before=self.rows()
        self.world.packet(0x23e,pickup(item,self.world.player_id))
        self.world.packet(0x232,place(item,0,0,3))
        self.assertIsNone(self.world.held_item);self.assertEqual(self.rows(),before)

    def test_menu_path_far_observation_and_late_map_attack_do_not_hit(self):
        self.grant(True);target=next(iter(self.world.targets))
        self.world.native_enabled=True;self.world.open_native(self.npc)
        before=self.rows();self.world.packet(0x231,target_action(1,target));self.assertEqual(self.rows(),before)
        self.world.native_close_ack(struct.pack('<I',0x383))
        action=target_action(1,target)
        for malformed in (action[:-2]+b'\x01\x19'+struct.pack('<HH',4304,3696),
                          action[:8]+b'\x01'+action[9:]):
            self.world.packet(0x231,malformed);self.assertEqual(self.rows(),before)
        self.world.commit(dict(self.world.character,x=100,y=100))
        before=self.rows();self.world.packet(0x231,action);self.assertEqual(self.rows(),before)
        self.world.command('!travel K08');before=self.rows()
        self.world.packet(0x231,action);self.assertEqual(self.rows(),before)
        self.world.packet(0x370,READY);before=self.rows()
        self.world.packet(0x231,action);self.assertEqual(self.rows(),before)


if __name__=='__main__':unittest.main()
