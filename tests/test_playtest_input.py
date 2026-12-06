"""Version 1.1.0: isolated input, resume and empty-account creation guards."""
import json
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import playtest_input as tool
import launch_playtest as launcher


class PlaytestInputGuardTests(unittest.TestCase):
    def test_only_active_isolated_manifest_can_reach_native_input(self):
        with tempfile.TemporaryDirectory() as directory,patch.object(tool,'ROOT',Path(directory)):
            root=Path(directory);folder=root/'runs/test';folder.mkdir(parents=True)
            path=folder/'session.json'
            valid=dict(pid=123,exe=str(folder/'runtime/ArcaneLocal.exe'),
                       save=str(folder/'playtest.sqlite3'),actual_saves_used=False)
            path.write_text(json.dumps(valid));self.assertEqual(tool.validated_session(path)[1],valid)
            for mutation in ({'actual_saves_used':True},{'actual_saves_used':None},
                             {'ended':'2026-12-06'},{'pid':0},
                             {'exe':str(root/'runtime/ArcaneLocal.exe')},
                             {'save':str(root/'saves/arcane.sqlite3')}):
                with self.subTest(mutation=mutation):
                    path.write_text(json.dumps(valid|mutation))
                    with self.assertRaises(ValueError):tool.validated_session(path)
            outside=root/'session.json';outside.write_text(json.dumps(valid))
            with self.assertRaises(ValueError):tool.validated_session(outside)


class PlaytestResumeTests(unittest.TestCase):
    def test_empty_account_has_no_seeded_stats_and_refuses_existing_or_external_save(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, 'ROOT', Path(directory)):
            root = Path(directory)
            folder = root/'runs/new'
            folder.mkdir(parents=True)
            save = folder/'playtest.sqlite3'
            launcher.create_test_save(save, empty_account=True)
            with closing(sqlite3.connect(save)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM characters').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT count(*) FROM items').fetchone()[0], 0)
            before = hashlib.sha256(save.read_bytes()).hexdigest()
            with self.assertRaises(ValueError):
                launcher.create_test_save(save, empty_account=True)
            self.assertEqual(hashlib.sha256(save.read_bytes()).hexdigest(), before)
            outside = root/'saves/arcane.sqlite3'
            with self.assertRaises(ValueError):
                launcher.create_test_save(outside, empty_account=True)
            self.assertFalse(outside.exists())
            for extra in ({'seed_session':folder/'session.json'}, {'quiet_inventory':True},
                          {'preserve_state':True}):
                fresh = folder/'refused.sqlite3'
                with self.assertRaises(ValueError):
                    launcher.create_test_save(fresh, empty_account=True, **extra)
                self.assertFalse(fresh.exists())
            fixture = folder/'fixture.sqlite3'
            launcher.create_test_save(fixture)
            with closing(sqlite3.connect(fixture)) as db:
                row = db.execute('SELECT name,appearance FROM characters').fetchone()
                self.assertEqual(row[0], 'Playtest')
                self.assertEqual(json.loads(row[1]), launcher.PLAYTEST_APPEARANCE)

    def test_resume_preserves_all_state_and_refuses_active_real_or_overwrite_paths(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, 'ROOT', Path(directory)):
            root = Path(directory)
            folder = root/'runs/ended'
            folder.mkdir(parents=True)
            source = folder/'playtest.sqlite3'
            with closing(sqlite3.connect(source)) as db:
                db.execute('CREATE TABLE state(id INTEGER PRIMARY KEY,hp,items,quest,respawn_due,corpse_until)')
                db.execute('INSERT INTO state VALUES(1,72,?,1,1000,2000)', ('one earned food',))
                db.commit()
                before = list(db.iterdump())
            original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            manifest = folder/'session.json'
            valid = dict(save=str(source), actual_saves_used=False, ended='2026-12-06')
            manifest.write_text(json.dumps(valid))
            target = root/'runs/resumed/playtest.sqlite3'
            target.parent.mkdir()
            launcher.copy_test_save(manifest, target, preserve_state=True)
            with closing(sqlite3.connect(target)) as db:
                self.assertEqual(list(db.iterdump()), before)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original_hash)
            with self.assertRaises(ValueError):
                launcher.copy_test_save(manifest, target, preserve_state=True)
            fresh = root/'runs/resumed/new.sqlite3'
            for changes in ({'ended':None}, {'actual_saves_used':True},
                            {'save':str(root/'saves/arcane.sqlite3')}):
                manifest.write_text(json.dumps(valid | changes))
                with self.assertRaises(ValueError):
                    launcher.copy_test_save(manifest, fresh, preserve_state=True)
                self.assertFalse(fresh.exists())
            manifest.write_text(json.dumps(valid))
            with self.assertRaises(ValueError):
                launcher.copy_test_save(manifest, fresh, preserve_state=True, quiet_inventory=True)
            with self.assertRaises(ValueError):
                launcher.copy_test_save(manifest, root/'save.sqlite3', preserve_state=True)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original_hash)
