"""Version 1.0.0: permanent clothing migration and native moves, disposable saves."""
from contextlib import closing
import copy
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import unittest

import test_fireball as fireball
import test_rust_store as store_tests
import test_rust_migration as migration_tests
from test_rust_migration import snapshot
from test_rust_store import APPEARANCE
from test_rust_world import pickup, place
from test_buckler_equipment import probe_equipment
from native_codec import ARC, BUF

ROOT = Path(__file__).resolve().parents[1]


class StarterClothingTests(unittest.TestCase):
    setUpClass = classmethod(store_tests.RustStoreTests.setUpClass.__func__)
    setUp = migration_tests.RustMigrationTests.setUp
    seed = migration_tests.RustMigrationTests.seed
    run_command = migration_tests.RustMigrationTests.run_command
    run_store = store_tests.RustStoreTests.run_store
    check_backup = migration_tests.RustMigrationTests.check_backup
    sql = fireball.FireballTests.sql

    def one(self, request):
        result = self.run_store([request])[0]
        self.assertIn('ok', result, result)
        return result['ok']

    def create(self, slot=0, gender=0, strength=15):
        appearance = list(APPEARANCE)
        appearance[0], appearance[4] = strength, gender
        return self.one(dict(op='create', slot=slot, name=f'Clothes{slot}', appearance=appearance))

    def saved(self, slot=0):
        return self.one(dict(op='get', slot=slot))

    def move(self, character, item, target, **changes):
        request = dict(op='move', owner=character['id'], revision=character['revision'],
                       wire_id=item['wire_id'], source=[item['container'], item['slot']],
                       destination=target)
        request.update(changes)
        return self.run_store([request])[0]

    def compat(self, **request):
        result = subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],
            input=json.dumps(request)+'\n', encoding='utf-8', capture_output=True,
            check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        return bytes.fromhex(json.loads(result.stdout)['ok'])

    def test_versions_one_through_fourteen_backup_and_reopen(self):
        commands = {8:'dungeon', 9:'campaign', 10:'support', 11:'medicine',
                    12:'nutrition', 13:'regional', 14:'resource'}
        for version in range(1, 15):
            with self.subTest(version=version):
                self.path = self.root/f'v{version}'/'save.sqlite3'
                if version <= 7:
                    self.seed(version, owners=1)
                else:
                    self.run_command(f'migrate-{commands[version]}-store')
                    self.create()
                before = snapshot(self.path, schema=True)
                result = self.run_command('migrate-wearable-store')
                self.assertEqual((result['from_version'], result['to_version']), (version, 15))
                self.check_backup(result['backup'], before)
                after = snapshot(self.path, schema=True)
                character = self.saved()
                self.assertEqual(character['name'], before['characters'][0]['name'])
                self.assertEqual(len([i for i in character['items'] if i['definition_id'] in (105,106,108)]), 3)
                if version == 14:
                    expected = copy.deepcopy(before)
                    expected['user_version'] = 15
                    self.assertEqual(after, expected)
                self.assertEqual(self.run_command('migrate-wearable-store'),
                    dict(from_version=15, to_version=15, backup=None, npc_owners=[]))
                self.assertEqual(self.run_command('migrate-resource-store')['to_version'], 15)
                self.assertEqual(snapshot(self.path, schema=True), after)

    def test_late_migration_rejection_preserves_all_state_and_verified_backup(self):
        self.run_command('migrate-resource-store')
        self.create()
        # Shape is valid; ownership validation after the version change must fail.
        self.sql("UPDATE items SET origin_key='wrong' WHERE definition_id=105")
        before = snapshot(self.path, schema=True)
        self.run_command('migrate-wearable-store', success=False)
        self.assertEqual(snapshot(self.path, schema=True), before)
        backups = list((self.path.parent/'backups').glob('*.sqlite3'))
        self.assertEqual(len(backups), 1)
        self.check_backup(backups[0], before)

    def test_future_schema_refused_without_write(self):
        self.run_command('migrate-wearable-store')
        self.create()
        self.sql('PRAGMA user_version=18')
        before = snapshot(self.path, schema=True)
        self.run_command('migrate-wearable-store', success=False)
        self.run_store([dict(op='get', slot=0)], success=False)
        self.assertEqual(snapshot(self.path, schema=True), before)

    def test_legacy_mode_cannot_make_a_save_older_servers_cannot_read(self):
        self.run_command('migrate-resource-store')
        character = self.create()
        item = next(i for i in character['items'] if i['definition_id'] == 105)
        before = snapshot(self.path, schema=True)
        self.assertEqual(self.move(character, item, [0,1]),
                         {'error':'starter clothing requires schema15'})
        self.assertEqual(snapshot(self.path, schema=True), before)
        original = self.compat(op='player', character=character, preview=False)
        self.run_command('migrate-wearable-store')
        self.assertEqual(self.compat(op='player', character=self.saved(), preview=False), original)

    def test_both_genders_all_clothes_identity_color_and_native_full_roundtrip(self):
        self.run_command('migrate-wearable-store')
        for gender in (0,1):
            character = self.create(gender, gender)
            initial = self.compat(op='player', character=character, preview=False)
            for definition in (105,106,108):
                item = next(i for i in character['items'] if i['definition_id'] == definition)
                original = dict(item)
                equipment_slot = item['slot']
                result = self.move(character, item, [0,41])
                self.assertIn('ok', result, result)
                character = result['ok']
                item = next(i for i in character['items'] if i['wire_id'] == original['wire_id'])
                self.assertEqual(item, dict(original, container=0, slot=41))
                raw = self.compat(op='player', character=character, preview=False)
                codec,*_ = probe_equipment.fixture(raw, 'bag', 41)
                self.assertEqual(probe_equipment.native_player(codec), raw)
                self.assertEqual(self.saved(gender), character)
                result = self.move(character, item, [1,equipment_slot])
                self.assertIn('ok', result, result)
                character = result['ok']
                raw = self.compat(op='player', character=character, preview=False)
                codec,*_ = probe_equipment.fixture(raw, 'equipment', equipment_slot)
                self.assertEqual(probe_equipment.native_player(codec), raw)
                self.assertEqual(raw, initial)

    def test_wrong_owner_location_revision_and_destinations_are_atomic(self):
        self.run_command('migrate-wearable-store')
        character = self.create()
        other = self.create(1)
        item = next(i for i in character['items'] if i['definition_id'] == 105)
        for changes in (dict(owner=other['id'], revision=other['revision']),
                        dict(revision=character['revision']+1), dict(source=[0,1]),
                        dict(destination=[1,1]), dict(destination=[2,0]),
                        dict(destination=[0,42]), dict(destination=[0,0])):
            before = snapshot(self.path, schema=True)
            self.assertIn('error', self.move(character, item, [0,1], **changes))
            self.assertEqual(snapshot(self.path, schema=True), before)
        # A late character update failure must undo the already moved item.
        self.sql("CREATE TRIGGER fail_clothes BEFORE UPDATE ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
        before = snapshot(self.path, schema=True)
        self.assertIn('error', self.move(character, item, [0,1]))
        self.assertEqual(snapshot(self.path, schema=True), before)

    def test_identity_color_origin_hair_and_duplicate_corruption_rejected(self):
        mutations = (
            "UPDATE items SET color=4 WHERE definition_id=105",
            "UPDATE items SET origin_key='wrong' WHERE definition_id=106",
            "UPDATE items SET wire_id=3000000 WHERE definition_id=108",
            "DELETE FROM items WHERE definition_id=105",
            "UPDATE items SET container=0,slot=3 WHERE definition_id BETWEEN 614 AND 630",
            "UPDATE items SET container=2,slot=3 WHERE definition_id=105",
            "INSERT INTO items SELECT 3000000,owner_id,definition_id,quantity,0,3,color,'duplicate' FROM items WHERE definition_id=105",
        )
        for index, mutation in enumerate(mutations):
            with self.subTest(mutation=mutation):
                self.path = self.root/f'corrupt-{index}.sqlite3'
                self.run_command('migrate-wearable-store')
                self.create()
                self.sql(mutation)
                before = snapshot(self.path, schema=True)
                self.assertIn('error', self.run_store([dict(op='get', slot=0)])[0])
                self.assertEqual(snapshot(self.path, schema=True), before)

    def test_strength_ten_required_to_equip_but_not_unequip(self):
        self.run_command('migrate-wearable-store')
        for strength in (9,10):
            character = self.create(strength-9, strength=strength)
            for definition in (105,106,108):
                item = next(i for i in character['items'] if i['definition_id'] == definition)
                equipment_slot = item['slot']
                result = self.move(character, item, [0,definition-104])
                self.assertIn('ok', result, result)
                character = result['ok']
                item = next(i for i in character['items'] if i['definition_id'] == definition)
                before = snapshot(self.path, schema=True)
                result = self.move(character, item, [1,equipment_slot])
                if strength == 9:
                    self.assertEqual(result, {'error':'starter clothing requirements not met'})
                    self.assertEqual(snapshot(self.path, schema=True), before)
                else:
                    self.assertIn('ok', result, result)
                    character = result['ok']

    def test_original_quantity_and_bag_cell_response_semantics(self):
        self.run_command('migrate-wearable-store')
        character = self.create()
        item = next(i for i in character['items'] if i['definition_id']==105)
        raw = self.compat(op='player', character=character, preview=False)
        for slot in (1,3,41):
            codec,_,player,_,pointer,_,ui,bag,_,eq = probe_equipment.fixture(raw,'equipment',2)
            player = character['object_id']
            codec.put(0x533510,player)
            probe_equipment.pick(codec,player,item['wire_id'],pointer)
            probe_equipment.place(codec,player,item['wire_id'],0,slot,3,operation=1)
            positions = [i for i in range(42) if codec.get(bag+i*4)==pointer]
            self.assertEqual(codec.get(eq+2*4),0)
            self.assertEqual(positions,[1])
            echoed = probe_equipment.native_player(codec)
            # Canonical whole-object response picks the first free bag cell.
            codec,_,player,_,pointer,_,ui,bag,_,eq = probe_equipment.fixture(raw,'equipment',2)
            player = character['object_id']
            codec.put(0x533510,player)
            probe_equipment.pick(codec,player,item['wire_id'],pointer)
            probe_equipment.place(codec,player,item['wire_id'],0,0,3,operation=0)
            self.assertEqual(codec.get(bag+4),pointer)
            self.assertEqual(codec.get(eq+2*4),0)
            self.assertEqual(probe_equipment.native_player(codec),echoed)


class StarterClothingWorldTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    setUp = fireball.FireballTests.setUp
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick

    def running(self):
        return fireball.FireballTests.running(self, ('--wearables',))

    def compat(self, character):
        result = subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],
            input=json.dumps(dict(op='player', character=character, preview=False))+'\n',
            encoding='utf-8', capture_output=True, check=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW)
        return bytes.fromhex(json.loads(result.stdout)['ok'])

    def dispatch(self, codec, response):
        for frame in response['frames']:
            raw = bytes.fromhex(frame)
            self.assertEqual(struct.unpack_from('<I',raw,5)[0],0x1203)
            payload = raw[9:]
            codec.uc.mem_write(BUF,payload)
            codec.put(ARC+0x14,1)
            codec.put(ARC+0x24,BUF)
            codec.put(ARC+0x28,BUF+len(payload))
            codec.call(0x437350,0x58cc88,[ARC,0x1203])
            self.assertEqual(codec.get(ARC+0x24),BUF+len(payload))

    def test_live_drag_cancel_move_and_reconnect_equal_original_client(self):
        with self.running():
            for definition in (105,106,108):
                character = self.state['character']
                item = next(i for i in character['items'] if i['definition_id']==definition)
                raw = self.compat(character)
                codec,_,_,_,pointer,_,ui,bag,_,eq = probe_equipment.fixture(raw,'equipment',item['slot'])
                codec.put(0x533510,character['object_id'])
                codec.put(ui+0x1800,pointer)
                before = self.snapshot()
                self.dispatch(codec,self.packet(pickup(item,character['object_id'])))
                self.assertEqual(self.snapshot(),before)
                # Original cursor cleanup sends229 and restores the equipped object.
                self.dispatch(codec,self.packet(struct.pack('<IBI',0x229,0,item['wire_id'])))
                self.assertEqual(self.snapshot(),before)
                self.assertIsNone(self.state['held_item'])
                self.assertEqual(probe_equipment.native_player(codec),raw)
                codec.put(ui+0x1800,pointer)
                self.dispatch(codec,self.packet(pickup(item,character['object_id'])))
                # Actual GUI capture: quantity1, hovered bag cell3, source3.
                self.dispatch(codec,self.packet(place(item,0,3,3,operation=1)))
                self.assertIsNone(self.state['held_item'])
                self.assertEqual(probe_equipment.native_player(codec),self.compat(self.state['character']))
                moved = next(i for i in self.state['character']['items'] if i['wire_id']==item['wire_id'])
                self.assertEqual((moved['container'],moved['color']),(0,item['color']))
                codec.put(ui+0x1800,pointer)
                self.dispatch(codec,self.packet(pickup(moved,character['object_id'])))
                self.dispatch(codec,self.packet(place(moved,1,item['slot'],1,operation=1)))
                self.assertEqual(probe_equipment.native_player(codec),raw)
            # Disconnect with a held garment. Durable location remains the equipped slot.
            self.packet(pickup(item,character['object_id']))
            before = self.snapshot()
        with self.running():
            self.assertIsNone(self.state['held_item'])
            self.assertEqual(self.snapshot(),before)

    def test_full_bag_and_late_sql_failure_restore_held_item(self):
        with self.running():
            item = next(i for i in self.state['character']['items'] if i['definition_id']==105)
            player = self.state['character']['object_id']
            self.sql("CREATE TRIGGER fail_move BEFORE UPDATE ON characters BEGIN SELECT RAISE(ABORT,'injected'); END")
            before = self.snapshot()
            self.packet(pickup(item,player));self.packet(place(item,0,0,3))
            self.assertEqual(self.snapshot(),before)
            self.assertIsNone(self.state['held_item'])
            self.sql('DROP TRIGGER fail_move')
        used = {row[0] for row in self.sql('SELECT slot FROM items WHERE container=0')}
        for slot in set(range(42))-used:
            self.sql('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot) VALUES(?,1,135,1,0,?)',
                     (120000000+slot,slot))
        with self.running():
            before = self.snapshot()
            self.packet(pickup(item,player));self.packet(place(item,0,0,3))
            self.assertEqual(self.snapshot(),before)
            self.assertIsNone(self.state['held_item'])


if __name__ == '__main__':
    unittest.main()
