"""Version 1.2.0: freeze-to-stage fixture preservation and exact context guards."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from arcane import update
from stage_candidate import stage
import freeze_candidate as freeze


class StageCandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.installed={'runtime/ArcaneLocal.exe':b'old client',
            'arcane/rust/target/release/arcane-server.exe':b'old server',
            'arcane/example.py':b'old source','saves/actual.sqlite3':b'untouched marker'}
        for name,raw in self.installed.items():update.replace_bytes(self.root/name,raw)

    def accepted(self,name,**extra):
        data={'runtime/ArcaneLocal.exe':b'client '+name.encode(),
            'arcane/rust/target/release/arcane-server.exe':b'server '+name.encode(),
            'arcane/example.py':b'source '+name.encode(),'tests/new.py':b'new test'}
        data.update(extra)
        archive=self.root/(name+'.zip')
        with zipfile.ZipFile(archive,'x') as z:
            for path,raw in data.items():z.writestr(path,raw)
        accepted=self.root/(name+'.json')
        update.write_json(accepted,dict(installed=False,actual_saves_used=False,
            validation=['synthetic test fixture'],archive=str(archive),
            archive_sha256=update.current_hash(archive),
            files={path:update.digest(raw) for path,raw in data.items()}))
        return accepted,data

    def unchanged_install(self):
        for name,raw in self.installed.items():self.assertEqual((self.root/name).read_bytes(),raw)
        self.assertFalse((self.root/'tests/new.py').exists())

    def test_exact_rehearsal_stages_complete_release_without_installing(self):
        accepted,data=self.accepted('a')
        result=stage(self.root,accepted,'release-a')
        self.unchanged_install();self.assertTrue(result['passed']);self.assertFalse(result['installed'])
        pending=json.loads((self.root/'updates/pending.json').read_bytes())
        bundle,rows=update.validate_manifest(self.root,pending)
        self.assertEqual({r['path'] for r in rows},set(data))
        self.assertFalse((bundle/'transaction.json').exists())
        with zipfile.ZipFile(result['backup']) as z:
            for name,raw in data.items():self.assertEqual(z.read('after/'+name),raw)
            for name,raw in self.installed.items():
                if name in data:self.assertEqual(z.read('before/'+name),raw)
        with self.assertRaisesRegex(ValueError,'Pending update changed'):
            stage(self.root,accepted,'another-release')
        self.unchanged_install()

    def test_superseding_preserves_old_bundle_and_requires_exact_current_pending(self):
        accepted,_=self.accepted('a');first=stage(self.root,accepted,'release-a')
        pending=self.root/'updates/pending.json';old=pending.read_bytes()
        old_archive=Path(first['backup']).read_bytes()
        accepted,_=self.accepted('b')
        with self.assertRaisesRegex(ValueError,'Pending update changed'):
            stage(self.root,accepted,'release-b','0'*64)
        self.assertEqual(pending.read_bytes(),old)
        second=stage(self.root,accepted,'release-b',update.digest(old))
        self.assertEqual((self.root/'updates/release-b/superseded-pending.json').read_bytes(),old)
        self.assertEqual(Path(first['backup']).read_bytes(),old_archive)
        self.assertEqual(second['superseded_pending_sha256'],update.digest(old))
        self.unchanged_install()

    def test_unchanged_rust_test_context_is_verified_but_changed_context_is_rejected(self):
        name='tests/rust_core.rs';raw=b'original Rust test'
        update.replace_bytes(self.root/name,raw)
        accepted,_=self.accepted('a',**{name:raw})
        result=stage(self.root,accepted,'release-a')
        self.assertNotIn(name,{row['path'] for row in result['manifest']['files']})
        self.assertEqual((self.root/name).read_bytes(),raw)
        pending=self.root/'updates/pending.json';old=pending.read_bytes()
        accepted,_=self.accepted('b',**{name:b'changed Rust test'})
        with self.assertRaisesRegex(ValueError,'Rust test context differs'):
            stage(self.root,accepted,'release-b',update.digest(old))
        self.assertEqual(pending.read_bytes(),old)
        self.unchanged_install()

    def test_rehearsal_and_final_publication_failures_keep_prior_pending(self):
        accepted,_=self.accepted('a');stage(self.root,accepted,'release-a')
        pending=self.root/'updates/pending.json';old=pending.read_bytes()
        accepted,_=self.accepted('b')
        with patch.object(update,'apply_pending',side_effect=OSError('injected rehearsal')):
            with self.assertRaisesRegex(OSError,'injected rehearsal'):
                stage(self.root,accepted,'failed-rehearsal',update.digest(old))
        self.assertFalse((self.root/'updates/failed-rehearsal').exists())
        self.assertEqual(pending.read_bytes(),old)
        write=update.write_json
        def fail_publication(path,value):
            if path==pending:raise OSError('injected publication')
            return write(path,value)
        with patch.object(update,'write_json',side_effect=fail_publication):
            with self.assertRaisesRegex(OSError,'injected publication'):
                stage(self.root,accepted,'failed-publication',update.digest(old))
        self.assertEqual(pending.read_bytes(),old)
        self.assertTrue((self.root/'updates/failed-publication/acceptance.json').is_file())
        self.unchanged_install()

    def test_freeze_requires_and_preserves_schema_fixture_without_installing_it(self):
        candidate=self.root/'runs/candidate'
        manifest=self.root/'runs/accepted/acceptance.json'
        archive=self.root/'backups/candidate.zip'
        manifest.parent.mkdir(parents=True);archive.parent.mkdir()
        files={'arcane/example.py':b'new source','tests/test_cat_soul.py':b'test context',
            'runtime/ArcaneLocal.exe':b'new client',
            'arcane/rust/target/release/arcane-server.exe':b'new server'}
        for name,raw in files.items():update.replace_bytes(candidate/name,raw)
        argv=['freeze','--candidate',str(candidate),'--archive',str(archive),
            '--manifest',str(manifest),'--record','D-A-105','--binary','release',
            '--evidence','temporary-root fixture regression']
        with patch.object(freeze,'ROOT',self.root),patch('sys.argv',argv):
            with self.assertRaisesRegex(ValueError,'Missing frozen schema-v5'):
                freeze.main()
            self.assertFalse(archive.exists());self.assertFalse(manifest.exists())
            fixture='tests/fixtures/schema-v5.zip'
            raw=b'unchanged archived migration source'
            update.replace_bytes(candidate/fixture,raw)
            update.replace_bytes(self.root/fixture,raw)
            update.replace_bytes(candidate/'tests/fixtures/unrelated.zip',b'not included')
            update.replace_bytes(candidate/'saves/actual.sqlite3',b'not included')
            with contextlib.redirect_stdout(io.StringIO()):freeze.main()
        frozen=json.loads(manifest.read_bytes())
        self.assertEqual(set(frozen['files']),set(files)|{fixture})
        with zipfile.ZipFile(archive) as z:self.assertEqual(z.read(fixture),raw)
        result=stage(self.root,manifest,'frozen-release')
        self.assertNotIn(fixture,{r['path'] for r in result['manifest']['files']})
        self.assertEqual((self.root/fixture).read_bytes(),raw)
        self.unchanged_install()
        pending=self.root/'updates/pending.json';before=pending.read_bytes()
        (self.root/fixture).write_bytes(b'changed installed fixture')
        with self.assertRaisesRegex(ValueError,'schema fixture context differs'):
            stage(self.root,manifest,'reject-changed',update.digest(before))
        self.assertEqual(pending.read_bytes(),before)
        (self.root/fixture).unlink()
        with self.assertRaisesRegex(ValueError,'schema fixture context differs'):
            stage(self.root,manifest,'reject-missing',update.digest(before))
        self.assertEqual(pending.read_bytes(),before)

    def test_changed_archive_pending_install_and_forbidden_targets_are_rejected(self):
        accepted,_=self.accepted('a')
        manifest=json.loads(accepted.read_bytes())
        Path(manifest['archive']).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'archive changed'):stage(self.root,accepted,'bad-a')
        accepted,_=self.accepted('b',**{'saves/actual.sqlite3':b'forbidden'})
        with self.assertRaisesRegex(ValueError,'allowlist'):stage(self.root,accepted,'bad-b')
        accepted,_=self.accepted('c');stage(self.root,accepted,'release-c')
        pending=self.root/'updates/pending.json';old=pending.read_bytes()
        update.replace_bytes(self.root/'arcane/example.py',b'user edit')
        accepted,_=self.accepted('d')
        with self.assertRaisesRegex(ValueError,'installed files'):
            stage(self.root,accepted,'bad-d',update.digest(old))
        self.assertEqual(pending.read_bytes(),old)
        self.assertEqual((self.root/'arcane/example.py').read_bytes(),b'user edit')


if __name__=='__main__':unittest.main()
