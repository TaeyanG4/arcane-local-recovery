"""Version 1.3.0: require the tested client and server identities before freezing.

Read-only candidate input; creates a new ZIP and hash manifest. No installation.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import zipfile

from _bootstrap import ROOT

SCHEMA_FIXTURE = 'tests/fixtures/schema-v5.zip'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inside(path, parent):
    path = path.resolve()
    if path == parent or not path.is_relative_to(parent):
        raise ValueError(f'Expected a child of {parent}')
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--candidate', type=Path, required=True)
    p.add_argument('--archive', type=Path, required=True)
    p.add_argument('--manifest', type=Path, required=True)
    p.add_argument('--record', required=True)
    p.add_argument('--binary', choices=('debug', 'release'), required=True)
    p.add_argument('--expected-client-sha256', required=True)
    p.add_argument('--expected-server-sha256', required=True)
    p.add_argument('--evidence', action='append', default=[])
    p.add_argument('--limitation', action='append', default=[])
    args = p.parse_args()
    candidate = inside(args.candidate, (ROOT/'runs').resolve())
    archive = inside(args.archive, (ROOT/'backups').resolve())
    manifest = inside(args.manifest, (ROOT/'runs').resolve())
    if (archive.suffix != '.zip' or manifest.suffix != '.json'
            or not re.fullmatch(r'D-[A-Z]+-\d+', args.record)
            or archive.exists() or manifest.exists()):
        raise ValueError('Expected a new ZIP and JSON manifest with a discovery ID')
    if not candidate.is_dir() or not archive.parent.is_dir() or not manifest.parent.is_dir():
        raise ValueError('Candidate and output parent directories must exist')
    if (candidate/'tests/test_cat_soul.py').is_file() and not (candidate/SCHEMA_FIXTURE).is_file():
        raise ValueError('Missing frozen schema-v5 test fixture')
    paths = []
    for top in ('arcane', 'tests', 'tools'):
        start = candidate/top
        if start.is_symlink() or start.is_junction():
            raise ValueError('Source roots must not be links')
        for folder, dirs, names in os.walk(start, followlinks=False):
            dirs[:] = [d for d in dirs if d not in ('target', 'pydeps', '__pycache__')
                       and not (Path(folder)/d).is_symlink()
                       and not (Path(folder)/d).is_junction()]
            for name in names:
                path = Path(folder)/name
                if (path.suffix in ('.py', '.rs', '.json', '.toml', '.lock', '.sql')
                        or path.relative_to(candidate).as_posix() == SCHEMA_FIXTURE):
                    if path.is_symlink() or not path.resolve().is_relative_to(candidate):
                        raise ValueError('Source file escapes candidate')
                    paths.append(path)
    if (candidate/'tests/test_cat_soul.py').is_file() and candidate/SCHEMA_FIXTURE not in paths:
        raise ValueError('Frozen schema-v5 test fixture must be an unlinked candidate file')
    binary = candidate/f'arcane/rust/target/{args.binary}/arcane-server.exe'
    if not binary.is_file() or not binary.resolve().is_relative_to(candidate):
        raise ValueError('Missing candidate server binary')
    paths.append(binary)
    client = candidate/'runtime/ArcaneLocal.exe'
    if not client.is_file() or not client.resolve().is_relative_to(candidate):
        raise ValueError('Missing candidate client binary')
    paths.append(client)
    # A copied previous client can be structurally valid yet select an older
    # feature set. Require the exact identities established by acceptance tests.
    for path, expected, kind in ((client, args.expected_client_sha256, 'client'),
                                 (binary, args.expected_server_sha256, 'server')):
        if not re.fullmatch(r'[0-9a-f]{64}', expected) or sha(path.read_bytes()) != expected:
            raise ValueError(f'Candidate {kind} differs from tested identity')
    hashes = {}
    with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(paths):
            data = path.read_bytes()
            name = path.relative_to(candidate).as_posix()
            hashes[name] = sha(data)
            z.writestr(name, data)
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None:
            raise ValueError('Archive CRC mismatch')
        for name, digest in hashes.items():
            if sha(z.read(name)) != digest or sha((candidate/name).read_bytes()) != digest:
                raise ValueError('Archive mismatch or candidate changed during snapshot')
    result = dict(record=args.record, created=datetime.now(timezone.utc).isoformat(),
        installed=False, actual_saves_used=False, source=str(candidate),
        archive=str(archive), archive_sha256=sha(archive.read_bytes()), files=hashes,
        validation=args.evidence, limitations=args.limitation,
        tested_binaries=dict(client=args.expected_client_sha256, server=args.expected_server_sha256))
    with manifest.open('x', encoding='utf-8') as f:
        f.write(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(dict(files=len(hashes), archive=str(archive),
        sha256=result['archive_sha256'], manifest=str(manifest))))


if __name__ == '__main__':
    main()
