"""Version 1.2.0: preserve unchanged Rust and schema-fixture test context.

Generalizes frozen D98 one-shot packaging evidence. Rehearses exact payloads
in a disposable root before publishing pending.json. No saves or game control.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile
import zipfile

from _bootstrap import ROOT
from arcane import update


def stage(root, accepted, bundle_name, supersede_sha256=None):
    root = Path(root).resolve()
    accepted = Path(accepted).resolve()
    accepted_bytes = accepted.read_bytes()
    evidence = json.loads(accepted_bytes)
    if (evidence.get('installed') is not False
            or evidence.get('actual_saves_used') is not False
            or not evidence.get('validation')
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}', bundle_name)):
        raise ValueError('Expected a validated, uninstalled release and safe bundle name')
    archive = Path(evidence['archive'])
    if update.current_hash(archive) != evidence['archive_sha256']:
        raise ValueError('Frozen archive changed')
    expected = evidence['files']
    required = ('runtime/ArcaneLocal.exe', 'arcane/rust/target/release/arcane-server.exe')
    if any(name not in expected for name in required):
        raise ValueError('A matching client and release server must be frozen together')
    payloads = {}
    with zipfile.ZipFile(archive) as z:
        if len(z.namelist()) != len(expected) or set(z.namelist()) != set(expected):
            raise ValueError('Frozen file list changed or contains duplicates')
        for name, digest in expected.items():
            rust_context = name.startswith('tests/') and Path(name).suffix == '.rs'
            context_only = rust_context or name == 'tests/fixtures/schema-v5.zip'
            target = (update.local_path(root, name) if name == 'arcane/update.py' or context_only
                      else update.target_path(root, name))
            raw = z.read(name)
            if update.digest(raw) != digest:
                raise ValueError('Frozen member changed: ' + name)
            if context_only:
                # The frozen source includes these tests, but the installer
                # cannot replace them. Never silently omit a changed test.
                if update.current_hash(target) != digest:
                    kind = 'Rust test' if rust_context else 'schema fixture'
                    raise ValueError('Frozen '+kind+' context differs: ' + name)
                continue
            # The updater cannot safely replace itself mid-transaction.
            if name == 'arcane/update.py':
                if update.current_hash(target) != digest:
                    raise ValueError('Updater changes require a separate delivery')
            else:
                payloads[name] = raw
    updates = update.local_path(root, 'updates')
    updates.mkdir(exist_ok=True)
    with update.update_lock(update.local_path(root, 'updates/apply.lock')):
        pending = update.local_path(root, 'updates/pending.json')
        previous = pending.read_bytes() if pending.is_file() else None
        if (None if previous is None else update.digest(previous)) != supersede_sha256:
            raise ValueError('Pending update changed; exact supersede digest is required')
        previous_manifest = json.loads(previous) if previous is not None else None
        if previous_manifest:
            old_bundle, old_rows = update.validate_manifest(root, previous_manifest)
            if update.local_path(old_bundle, 'transaction.json').exists():
                raise ValueError('Finish prior update recovery before staging another release')
            for row in old_rows:
                if update.current_hash(update.target_path(root, row['path'])) != row['before']:
                    raise ValueError('Prior pending update no longer matches installed files')
                if row['path'] not in payloads:
                    raise ValueError('Replacement release omits a pending target')
        bundle = update.local_path(root, 'updates/' + bundle_name)
        backup = update.local_path(root, 'backups/' + bundle_name + '-ready.zip')
        if bundle.exists() or backup.exists():
            raise ValueError('Delivery outputs must be new')
        before = {}
        for name in list(payloads):
            target = update.target_path(root, name)
            old = target.read_bytes() if target.is_file() else None
            if old == payloads[name] and name not in required:
                del payloads[name]
            else:
                before[name] = old
        rows = [dict(path=name, before=None if before[name] is None else update.digest(before[name]),
                     after=update.digest(payloads[name]))
                for name in sorted(payloads, key=lambda n: (n != required[0], n))]
        manifest = dict(version=1, bundle=bundle_name, files=rows)
        with tempfile.TemporaryDirectory(prefix='arcane-update-rehearsal-') as folder:
            rehearsal = Path(folder)
            for name, raw in before.items():
                if raw is not None:
                    update.replace_bytes(rehearsal/name, raw)
            for name, raw in payloads.items():
                update.replace_bytes(rehearsal/'updates'/bundle_name/'payload'/name, raw)
            update.write_json(rehearsal/'updates/pending.json', manifest)
            if not update.apply_pending(rehearsal) or update.apply_pending(rehearsal):
                raise ValueError('Update rehearsal failed')
            for row in rows:
                if update.current_hash(rehearsal/row['path']) != row['after']:
                    raise ValueError('Rehearsed payload mismatch')
                if row['before'] is not None and update.current_hash(
                        rehearsal/'updates'/bundle_name/'backup'/row['path']) != row['before']:
                    raise ValueError('Rehearsed backup mismatch')
        for name, raw in payloads.items():
            update.replace_bytes(bundle/'payload'/name, raw)
        update.write_json(bundle/'manifest.json', manifest)
        if previous is not None:
            update.replace_bytes(bundle/'superseded-pending.json', previous)
        backup.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(backup, 'x', zipfile.ZIP_DEFLATED) as z:
            for name, raw in payloads.items():
                z.writestr('after/' + name, raw)
                if before[name] is not None:
                    z.writestr('before/' + name, before[name])
            z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
            if previous is not None:
                z.writestr('superseded-pending.json', previous)
        with zipfile.ZipFile(backup) as z:
            if z.testzip() is not None:
                raise ValueError('Delivery archive CRC mismatch')
            for row in rows:
                if update.digest(z.read('after/' + row['path'])) != row['after']:
                    raise ValueError('Archived payload mismatch')
                if row['before'] is not None and update.digest(z.read('before/' + row['path'])) != row['before']:
                    raise ValueError('Archived backup mismatch')
        update.validate_manifest(root, manifest)
        for row in rows:
            if update.current_hash(update.target_path(root, row['path'])) != row['before']:
                raise ValueError('Installed files changed while staging')
        if (pending.read_bytes() if pending.is_file() else None) != previous:
            raise ValueError('Pending update changed while staging')
        if accepted.read_bytes() != accepted_bytes:
            raise ValueError('Acceptance record changed while staging')
        result = dict(passed=True, installed=False, actual_saves_used=False,
            created=datetime.now(timezone.utc).isoformat(), accepted=str(accepted),
            accepted_sha256=update.digest(accepted_bytes), manifest=manifest,
            superseded_pending_sha256=supersede_sha256, backup=str(backup),
            backup_sha256=update.current_hash(backup),
            rehearsal='exact payload, backup hashes and second-launch noop verified')
        update.write_json(bundle/'acceptance.json', result)
        update.write_json(pending, manifest)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--accepted', type=Path, required=True)
    p.add_argument('--bundle', required=True)
    p.add_argument('--supersede-sha256')
    args = p.parse_args()
    result = stage(ROOT, args.accepted, args.bundle, args.supersede_sha256)
    print(json.dumps(dict(files=len(result['manifest']['files']), installed=False,
        backup=result['backup'], backup_sha256=result['backup_sha256'])))


if __name__ == '__main__':
    main()
