"""Version 1.0.0: apply a verified local update before importing the launcher.

No network access, game control or save access. An interrupted transaction is
rolled back before retrying. Payloads and backups stay under updates/.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def current_hash(path):
    return digest(path.read_bytes()) if path.is_file() else None


def local_path(root, name):
    if not isinstance(name, str) or not name or '\\' in name or ':' in name:
        raise ValueError('Invalid update path')
    parts = name.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError('Invalid update path')
    path = root.joinpath(*parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Update path escapes its root')
    for parent in [path, *path.parents]:
        if parent == root:
            break
        if parent.is_symlink() or parent.is_junction():
            raise ValueError('Update path crosses a link')
    return path


def target_path(root, name):
    path = local_path(root, name)
    allowed = (
        name in ('runtime/ArcaneLocal.exe', 'arcane/rust/target/release/arcane-server.exe')
        or name.startswith('arcane/') and path.suffix in ('.py', '.rs', '.sql', '.json', '.toml', '.lock')
        or name.startswith(('tests/', 'tools/')) and path.suffix == '.py'
        or name.startswith('docs/user/') and path.suffix == '.md'
    )
    if not allowed or name == 'arcane/update.py' or '/__pycache__/' in name:
        raise ValueError('Update target is outside the source/runtime allowlist')
    return path


def replace_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.arcane-update-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def write_json(path, value):
    replace_bytes(path, json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8'))


@contextmanager
def update_lock(path):
    with path.open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def validate_manifest(root, manifest):
    if manifest.get('version') != 1 or not re.fullmatch(r'[a-z0-9-]+', manifest.get('bundle', '')):
        raise ValueError('Invalid update manifest')
    bundle = local_path(root, 'updates/' + manifest['bundle'])
    rows = manifest.get('files')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2048:
        raise ValueError('Invalid update file list')
    seen = set()
    for row in rows:
        target_path(root, row['path'])
        key = row['path'].casefold()
        if key in seen:
            raise ValueError('Duplicate update target')
        seen.add(key)
        for field in ('before', 'after'):
            value = row[field]
            if field == 'before' and value is None:
                continue
            if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value):
                raise ValueError('Invalid update digest')
        payload = local_path(bundle, 'payload/' + row['path'])
        if current_hash(payload) != row['after']:
            raise ValueError('Update payload changed: ' + row['path'])
    return bundle, rows


def rollback(root, bundle, rows):
    # Validate the entire recovery set first; preserve unrelated user edits.
    for row in rows:
        value = current_hash(target_path(root, row['path']))
        if value not in (row['before'], row['after']):
            raise ValueError('Recovery found a changed file: ' + row['path'])
        if row['before'] is not None:
            backup = local_path(bundle, 'backup/' + row['path'])
            if current_hash(backup) != row['before']:
                raise ValueError('Recovery backup changed: ' + row['path'])
    for row in reversed(rows):
        target = target_path(root, row['path'])
        if current_hash(target) == row['before']:
            continue
        if row['before'] is None:
            target.unlink()
        else:
            replace_bytes(target, local_path(bundle, 'backup/' + row['path']).read_bytes())


def apply_pending(root=ROOT):
    root = Path(root).resolve()
    pending = local_path(root, 'updates/pending.json')
    if not pending.is_file():
        return False
    with update_lock(local_path(root, 'updates/apply.lock')):
        if not pending.is_file():
            return False
        manifest = json.loads(pending.read_text(encoding='utf-8'))
        bundle, rows = validate_manifest(root, manifest)
        journal = local_path(bundle, 'transaction.json')
        if journal.is_file():
            state = json.loads(journal.read_text(encoding='utf-8'))
            if state.get('manifest') != manifest:
                raise ValueError('Update recovery manifest changed')
            if state.get('status') == 'applied':
                if any(current_hash(target_path(root, r['path'])) != r['after'] for r in rows):
                    raise ValueError('Applied update files changed')
                pending.unlink()
                return True
            if state.get('status') == 'applying':
                rollback(root, bundle, rows)
                write_json(journal, dict(status='rolled_back', manifest=manifest))
            elif state.get('status') != 'rolled_back':
                raise ValueError('Invalid update transaction state')
        for row in rows:
            target = target_path(root, row['path'])
            if current_hash(target) != row['before']:
                raise ValueError('Installed file changed: ' + row['path'])
            if target.exists():
                # Open only: Windows refuses write access to a running image.
                # This preflight happens before any installed file is replaced.
                with target.open('r+b'):
                    pass
        for row in rows:
            if row['before'] is not None:
                backup = local_path(bundle, 'backup/' + row['path'])
                if backup.exists() and current_hash(backup) != row['before']:
                    raise ValueError('Existing update backup differs')
                replace_bytes(backup, target_path(root, row['path']).read_bytes())
        write_json(journal, dict(status='applying', manifest=manifest))
        try:
            for row in rows:
                target = target_path(root, row['path'])
                if current_hash(target) != row['before']:
                    raise ValueError('Installed file changed during update')
                replace_bytes(target, local_path(bundle, 'payload/' + row['path']).read_bytes())
            if any(current_hash(target_path(root, r['path'])) != r['after'] for r in rows):
                raise ValueError('Installed update verification failed')
            write_json(journal, dict(status='applied', manifest=manifest))
        except BaseException:
            rollback(root, bundle, rows)
            write_json(journal, dict(status='rolled_back', manifest=manifest))
            raise
        pending.unlink()
        return True


def main():
    try:
        if apply_pending():
            print('Arcane update applied. Previous files are backed up under updates/.')
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print('Arcane update was not applied. Close the game and launcher before retrying.')
        print(str(error))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
