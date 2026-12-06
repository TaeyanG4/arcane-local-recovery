"""Native HP policy and version14 migration; disposable databases only."""
from contextlib import closing
import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_rust_store as store_tests
import test_rust_migration as migration_tests
import test_fireball as fireball_tests
from test_rust_store import APPEARANCE
from test_rust_migration import snapshot

ROOT = Path(os.environ.get('ARCANE_TEST_ROOT', Path(__file__).resolve().parents[1]))


class NativeResourcesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = Path(os.environ.get('ARCANE_RESOURCE_TEST_BINARY',
            ROOT/'arcane/rust/target/debug/arcane-server.exe'))
        if not cls.binary.is_file():
            raise unittest.SkipTest('Rust resource candidate must be built')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/'save.sqlite3'

    run_store = store_tests.RustStoreTests.run_store
    run_command = migration_tests.RustMigrationTests.run_command
    check_backup = migration_tests.RustMigrationTests.check_backup
    ok = fireball_tests.FireballTests.ok
    packet = fireball_tests.FireballTests.packet
    tick = fireball_tests.FireballTests.tick

    def request(self, slot=0, race=0, stamina=18):
        appearance = list(APPEARANCE)
        appearance[3], appearance[10] = stamina, race
        return dict(op='create', slot=slot, name=f'Test{slot}', appearance=appearance)

    def one(self, request):
        result = self.run_store([request])[0]
        self.assertIn('ok', result)
        return result['ok']

    def test_fifty_five_created_caps_equal_original_full_reader_getter(self):
        sys.path.insert(0, str(ROOT/'inspection/astra-first-skill'))
        from probe_skill_integration import SkillCodec
        for race in range(11):
            self.path = self.root/f'race-{race}.sqlite3'
            report = self.run_command('migrate-resource-store')
            self.assertEqual((report['from_version'], report['to_version']), (0, 14))
            for slot, stamina in enumerate((1, 5, 18, 50, 99)):
                with self.subTest(race=race, stamina=stamina):
                    ch = self.one(self.request(slot, race, stamina))
                    native = SkillCodec()
                    native.construct()
                    wire = subprocess.run([str(self.binary.with_name('arcane-compat.exe'))],
                        input=json.dumps(dict(op='player', character=ch, preview=False))+'\n',
                        text=True, encoding='utf-8', capture_output=True, timeout=15,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    self.assertEqual(wire.returncode, 0, wire.stderr)
                    native.read_into(bytes.fromhex(json.loads(wire.stdout)['ok']))
                    self.assertEqual(ch['hp'], native.call(0x4829d0, native.actor))
                    # A full potion is rejected without touching any table.
                    ch = self.one(dict(op='grant', owner=ch['id']))
                    potion = next(i for i in ch['items'] if i['definition_id'] == 191)
                    before = snapshot(self.path, schema=True)
                    result = self.run_store([dict(op='potion', owner=ch['id'],
                        revision=ch['revision'], wire_id=potion['wire_id'])])[0]
                    self.assertIn('error', result)
                    self.assertEqual(snapshot(self.path, schema=True), before)

    def test_migration_clamps_only_overcap_hp_preserves_progress_and_backup(self):
        self.run_command('migrate-regional-store')
        cases = ((0, 18), (5, 1), (8, 1), (2, 5))
        for slot, (race, stamina) in enumerate(cases):
            ch = self.one(self.request(slot, race, stamina))
            self.one(dict(op='grant', owner=ch['id']))
        before = snapshot(self.path, schema=True)
        report = self.run_command('migrate-resource-store')
        self.assertEqual((report['from_version'], report['to_version']), (13, 14))
        self.check_backup(report['backup'], before)
        after = snapshot(self.path, schema=True)
        expected = copy.deepcopy(before)
        expected['user_version'] = 14
        for row, hp in zip(expected['characters'], (72, 4, 9, 25)):
            if row['hp'] > hp:
                row['hp'] = hp
                row['revision'] += 1
                row['updated_at'] = next(r['updated_at'] for r in after['characters'] if r['id'] == row['id'])
        self.assertEqual(after, expected)
        self.assertEqual(self.run_command('migrate-resource-store'),
            dict(from_version=14, to_version=14, backup=None, npc_owners=[]))
        self.assertEqual(snapshot(self.path, schema=True), after)

    def test_migration_write_failure_rolls_back_all_rows_and_retains_backup(self):
        self.run_command('migrate-regional-store')
        self.one(self.request(0, 5, 1))
        self.one(self.request(1, 8, 1))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TRIGGER fail_hp BEFORE UPDATE OF hp ON characters WHEN OLD.id=2 BEGIN SELECT RAISE(ABORT,'injected resource migration failure'); END")
            db.commit()
        before = snapshot(self.path, schema=True)
        self.run_command('migrate-resource-store', success=False)
        self.assertEqual(snapshot(self.path, schema=True), before)
        backups = list((self.path.parent/'backups').glob('*.sqlite3'))
        self.assertEqual(len(backups), 1)
        self.check_backup(backups[0], before)

    def test_all_legacy_versions_upgrade_and_keep_absolute_hp(self):
        commands = {8:'dungeon', 9:'campaign', 10:'support', 11:'medicine',
                    12:'nutrition', 13:'regional'}
        for version in range(1, 14):
            with self.subTest(version=version):
                self.path = self.root/f'v{version}'/'save.sqlite3'
                migration_tests.RustMigrationTests.seed(self, min(version, 7), owners=1)
                if version >= 8:
                    self.run_command(f'migrate-{commands[version]}-store')
                before = snapshot(self.path, schema=True)
                report = self.run_command('migrate-resource-store')
                self.assertEqual((report['from_version'], report['to_version']), (version, 14))
                self.check_backup(report['backup'], before)
                ch = self.one(dict(op='get', slot=0))
                self.assertEqual((ch['hp'], ch['experience'], ch['kills']), (22, 70, 7))
                after = snapshot(self.path, schema=True)
                self.run_command('migrate-resource-store')
                self.assertEqual(snapshot(self.path, schema=True), after)

    def test_natural_recovery_first_aid_and_rescue_use_native_cap(self):
        from arcane.skill_rules import EXPERIENCE
        self.run_command('migrate-resource-store')
        ch = self.one(self.request(race=8))
        ch['hp'] = 160
        self.one(dict(op='save', character=ch))
        self.now = 100.0
        world_binary = self.binary.with_name('arcane-world-check.exe')
        with patch.object(self, 'binary', world_binary):
            with fireball_tests.FireballTests.running(self):
                self.tick(10.01)
                self.assertEqual(self.state['character']['hp'], 162)
                self.tick(10.01)
                self.assertEqual(self.state['character']['hp'], 162)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE characters SET hp=100')
            db.execute('UPDATE knowledge_progress SET experience=? WHERE knowledge_id=11', (EXPERIENCE[21],))
            db.commit()
        ch = self.one(dict(op='get', slot=0))
        result = self.one(dict(op='use_medicine', use=dict(owner=ch['id'],
            revision=ch['revision'], ability=1202, target=ch['object_id'], epoch_ms=2000000)))
        self.assertEqual((result['healed'], result['character']['hp']), (17, 117))
        targets = self.one(dict(op='ensure_encounters', owner=ch['id'], map='K07'))
        target = next(t for t in targets if t['definition_id'] == 205)
        ch = result['character']
        ch.update(hp=1, x=target['x'], y=target['y'], z=target['z'], battle_mode=1)
        ch = self.one(dict(op='save', character=ch))
        result = self.one(dict(op='attack', owner=ch['id'], revision=ch['revision'],
            target_id=target['wire_id'], target_revision=target['revision'], epoch_ms=2001000))
        self.assertTrue(result[4])
        self.assertEqual(result[0]['hp'], 81)

    def test_potion_and_heal_share_native_cap_and_failed_use_is_atomic(self):
        self.run_command('migrate-resource-store')
        ch = self.one(self.request(race=8))
        self.assertEqual(ch['hp'], 162)
        ch = self.one(dict(op='grant', owner=ch['id']))
        potion = next(i for i in ch['items'] if i['definition_id'] == 191)
        ch['hp'] = 100
        ch = self.one(dict(op='save', character=ch))
        request = dict(op='potion', owner=ch['id'], revision=ch['revision'], wire_id=potion['wire_id'])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TRIGGER fail_hp BEFORE UPDATE OF hp ON characters BEGIN SELECT RAISE(ABORT,'injected potion failure'); END")
            db.commit()
        before = snapshot(self.path, schema=True)
        self.assertIn('error', self.run_store([request])[0])
        self.assertEqual(snapshot(self.path, schema=True), before)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('DROP TRIGGER fail_hp'); db.commit()
        ch, remaining = self.one(request)
        self.assertEqual((ch['hp'], remaining), (162, 4))
        before = snapshot(self.path, schema=True)
        self.assertIn('error', self.run_store([request])[0])
        self.assertEqual(snapshot(self.path, schema=True), before)
        ch['hp'] = 1
        ch = self.one(dict(op='save', character=ch))
        ch = self.one(dict(op='heal', owner=ch['id'], revision=ch['revision']))
        self.assertEqual(ch['hp'], 162)
        before = snapshot(self.path, schema=True)
        ch['hp'] = 163
        self.assertIn('error', self.run_store([dict(op='save', character=ch)])[0])
        self.assertEqual(snapshot(self.path, schema=True), before)


if __name__ == '__main__':
    unittest.main()
