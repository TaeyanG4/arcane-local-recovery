"""Verify an accepted source set and archive a scanned local source candidate.

Version: 1.0.0. Generalizes the preserved dungeon-species one-off snapshot.
Does not stage, publish, start the game, or read character saves.
"""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile

from _bootstrap import ROOT
from check_publication import check_files


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def local_file(name):
    path = ROOT / name
    if not path.resolve().is_relative_to(ROOT.resolve()) or path.is_symlink():
        raise ValueError(f'Not a local source file: {name}')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--accepted', type=Path, required=True)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--extra', action='append', default=[])
    args = parser.parse_args()
    if not re.fullmatch(r'[a-z0-9-]+', args.prefix) or args.output.exists():
        raise ValueError('Use a simple archive prefix and a new result path')
    accepted = json.loads(args.accepted.read_text(encoding='utf-8'))
    if accepted.get('passed') is not True or not accepted.get('source_sha256'):
        raise ValueError('Acceptance must contain passed:true and source hashes')
    for name, expected in accepted['source_sha256'].items():
        if digest(local_file(name).read_bytes()) != expected:
            raise ValueError(f'Accepted source changed: {name}')
    names = subprocess.check_output(
        ['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'],
        cwd=ROOT).decode('utf-8').strip('\0').split('\0')
    findings, total = check_files(ROOT, names)
    if findings:
        raise ValueError(findings)
    for name in args.extra:
        if not name.startswith(('inspection/', 'runs/')) or Path(name).suffix not in ('.py', '.json', '.md'):
            raise ValueError('Extra files must be named research source or result files')
    contents = {name: local_file(name).read_bytes() for name in sorted(set(names + args.extra))}
    manifest = {name: digest(raw) for name, raw in contents.items()}
    backup = ROOT / 'backups' / (args.prefix + '-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.zip')
    backup.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(backup, 'x', zipfile.ZIP_DEFLATED) as archive:
        for name, raw in contents.items():
            archive.writestr(name, raw)
        archive.writestr('snapshot-manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(backup) as archive:
        if archive.testzip() is not None or any(digest(archive.read(name)) != value for name, value in manifest.items()):
            raise ValueError('Archive failed CRC or manifest verification')
    result = dict(candidate_files=len(names), candidate_bytes=total, findings=findings,
                  verified_source_files=len(accepted['source_sha256']), extra_local_sources=args.extra,
                  backup=str(backup), backup_sha256=digest(backup.read_bytes()),
                  release_sha256=accepted.get('release_sha256'), uploaded=False,
                  gui_started=False, actual_saves_used=False)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
