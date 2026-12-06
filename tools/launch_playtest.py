"""Version 1.10.0: optional empty account for original GUI character creation.

Run under ro launch. Never reads the player's saves or stops another client.
Touch STOP in the run directory to stop this owned test session gracefully.
"""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import select
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import threading
import time

from _bootstrap import ROOT
from arcane.arcane_protocol import FrameReader
from arcane.character_store import CharacterStore
from arcane.client_window import check_startup_window
from arcane.display_settings import render_ini
from arcane.rust_server import RustServer

# Original defineattribute.h: skin0..15, hair16..31, clothes32..63.
PLAYTEST_APPEARANCE = [15,16,17,18,0,9,19,4,0,0,0,37,39]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_test_save(seed_session, save, *, preserve_state=False, quiet_inventory=False):
    seed_session = seed_session.resolve()
    runs = (ROOT / 'runs').resolve()
    if not seed_session.is_relative_to(runs):
        raise ValueError('Seed must be an ended isolated test session under runs/')
    previous = json.loads(seed_session.read_text(encoding='utf-8'))
    source = (seed_session.parent / 'playtest.sqlite3').resolve()
    save = save.resolve()
    if (previous.get('actual_saves_used') is not False or not previous.get('ended')
            or Path(previous['save']).resolve() != source
            or source.parent != seed_session.parent or not source.is_relative_to(runs)):
        raise ValueError('Seed must be an ended isolated test session')
    if save.exists() or not save.is_relative_to(runs) or save == source:
        raise ValueError('Destination must be a new isolated test save')
    if preserve_state and quiet_inventory:
        raise ValueError('Normal resume cannot suppress encounters')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src:
        with closing(sqlite3.connect(save)) as dst:
            src.backup(dst)
            if preserve_state:
                return
            # Explicit inventory-only fixture; never normal progression.
            until = int(time.time() * 1000) + 3_600_000
            dst.execute('UPDATE corpses SET visible_until_epoch_ms=?', (until,))
            dst.execute("UPDATE encounters SET respawn_due_epoch_ms=? WHERE state='cooldown'", (until,))
            dst.execute("""UPDATE encounters SET state='defeated',hp=0,
                respawn_due_epoch_ms=NULL WHERE EXISTS
                (SELECT 1 FROM corpses c WHERE c.owner_id=encounters.owner_id
                 AND c.spawn_key=encounters.spawn_key)""")
            if quiet_inventory:
                dst.execute("UPDATE encounters SET state='defeated',hp=0,respawn_due_epoch_ms=NULL")
            dst.commit()


def create_test_save(save, seed_session=None, *, quiet_inventory=False,
                     preserve_state=False, empty_account=False):
    save = save.resolve()
    if save.exists() or not save.is_relative_to((ROOT/'runs').resolve()):
        raise ValueError('Destination must be a new isolated test save')
    if empty_account and (seed_session or quiet_inventory or preserve_state):
        raise ValueError('Empty account cannot inherit or modify a seeded session')
    if seed_session is None:
        store = CharacterStore(save)
        if not empty_account:
            store.create(0, 'Playtest', PLAYTEST_APPEARANCE)
    else:
        copy_test_save(seed_session, save, preserve_state=preserve_state,
                       quiet_inventory=quiet_inventory)


def prepare(folder, client, renderer, seed_session=None, quiet_inventory=False,
            preserve_state=False, empty_account=False):
    runtime = folder / 'runtime'
    runtime.mkdir()
    for name in ('Arcane.res', 'Arcane.cfg', 'ddraw.dll', 'PInfo.dat'):
        shutil.copy2(ROOT / 'runtime' / name, runtime / name)
    shutil.copy2(client, runtime / 'ArcaneVerified.exe')
    raw = bytearray(client.read_bytes())
    if raw[0xb35b0:0xb35b8] != bytes.fromhex('566a006874885500'):
        raise ValueError('Unknown single-instance class; refuse test-only modification')
    # Only the test copy's single-instance function returns TRUE. FindWindowA in
    # 4b35b0 activates the user's existing game and exits before creating ours.
    # The production feature verifier still examines the unchanged reference;
    # evidence must disclose these six non-gameplay bytes in the launched copy.
    raw[0xb35b0:0xb35b6] = bytes.fromhex('b801000000c3')
    (runtime / 'ArcaneLocal.exe').write_bytes(raw)
    shutil.copytree(ROOT / 'runtime/client', runtime / 'client')
    # Original assets are shared read-only; config and mutable client files are
    # independent copies. Never recursively remove this directory of junctions.
    import _winapi
    for name in ('field', 'font', 'Music', 'sound', 'sprite', 'tile'):
        _winapi.CreateJunction(str(ROOT / 'runtime' / name), str(runtime / name))
    (runtime / 'ddraw.ini').write_text(render_ini(dict(
        version=1, width=1280, height=960, mode='windowed')).replace(
        'renderer=auto', 'renderer=' + renderer), encoding='ascii')
    save = folder / 'playtest.sqlite3'
    create_test_save(save, seed_session, preserve_state=preserve_state,
                     quiet_inventory=quiet_inventory, empty_account=empty_account)
    return runtime, save


class Relay(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, target, folder):
        self.target = target
        self.stopping = threading.Event()
        self.trace_lock = threading.Lock()
        self.trace = (folder / 'packets.jsonl').open('a', encoding='utf-8')
        super().__init__(('127.0.0.2', 6100), RelayConnection)

    def record(self, direction, data, reader):
        for marker, body in reader.feed(data):
            row = dict(at=datetime.now().isoformat(timespec='milliseconds'),
                       direction=direction, marker=marker.hex(), size=len(body),
                       opcode=f'{int.from_bytes(body[:4], "little"):04x}'
                       if marker == b'#' and len(body) >= 4 else None,
                       body=body.hex())
            with self.trace_lock:
                self.trace.write(json.dumps(row) + '\n')
                self.trace.flush()


class RelayConnection(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.create_connection(self.server.target, timeout=5) as upstream:
            upstream.settimeout(None)
            readers = {self.request: FrameReader(), upstream: FrameReader()}
            try:
                while not self.server.stopping.is_set():
                    ready, _, _ = select.select([self.request, upstream], [], [], .25)
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        outbound = source is self.request
                        self.server.record('client' if outbound else 'server', data, readers[source])
                        (upstream if outbound else self.request).sendall(data)
            except (ConnectionError, OSError):
                return


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--server', type=Path, required=True)
    p.add_argument('--client', type=Path, default=ROOT / 'runtime/ArcaneLocal.exe')
    p.add_argument('--minutes', type=float, default=45)
    p.add_argument('--renderer', choices=('auto', 'gdi'), default='auto')
    seed = p.add_mutually_exclusive_group()
    seed.add_argument('--empty-account', action='store_true',
                      help='Start with no characters; create one through the original game UI')
    seed.add_argument('--seed-test-session', type=Path,
                   help='Copy an ended test save and extend corpse/respawn deadlines for UI testing')
    seed.add_argument('--resume-test-session', type=Path,
                   help='Resume an ended test save without changing encounters, corpses or progression')
    p.add_argument('--quiet-inventory', action='store_true',
                   help='With a seed, suppress all encounters in the test copy for slow inventory UI checks')
    p.add_argument('--prepare-only', action='store_true')
    args = p.parse_args()
    folder = args.directory.resolve()
    runs = (ROOT / 'runs').resolve()
    if not folder.is_relative_to(runs) or folder == runs:
        raise ValueError('Playtest directory must be a dedicated child of runs/')
    if folder.exists() and any(folder.iterdir()):
        raise ValueError('Use a new empty playtest directory; existing data is preserved')
    if not 0 < args.minutes <= 120:
        raise ValueError('Session duration must be in (0,120] minutes')
    if args.quiet_inventory and args.seed_test_session is None:
        raise ValueError('Quiet inventory requires an ended isolated test seed')
    folder.mkdir(parents=True, exist_ok=True)
    runtime, save = prepare(folder, args.client.resolve(), args.renderer,
                            args.seed_test_session or args.resume_test_session,
                            args.quiet_inventory, bool(args.resume_test_session), args.empty_account)
    manifest = dict(version=1, started=datetime.now().isoformat(), save=str(save),
                    exe=str(runtime / 'ArcaneLocal.exe'),
                    server=str(args.server.resolve()), client_sha256=sha(runtime / 'ArcaneLocal.exe'),
                    reference_client_sha256=sha(runtime / 'ArcaneVerified.exe'),
                    test_only_change='single-instance function 0x4b35b0 returns TRUE (six bytes)',
                    server_sha256=sha(args.server.resolve()), test_character='Playtest',
                    relay='127.0.0.2:6100', renderer=args.renderer, actual_saves_used=False)
    if args.empty_account:
        manifest['character_creation'] = 'Empty isolated account; original GUI creation required'
    if args.seed_test_session:
        manifest['seed_test_session'] = str(args.seed_test_session.resolve())
        manifest['synthetic_prerequisite'] = ('Copied prior test save; corpse and cooldown visibility extended one hour; '
                                             'overlapping respawn suppressed in test copy')
        if args.quiet_inventory:
            manifest['synthetic_prerequisite'] += '; all live encounters suppressed for inventory-only observation'
    if args.resume_test_session:
        manifest['resumed_test_session'] = str(args.resume_test_session.resolve())
        manifest['save_copy_policy'] = 'SQLite backup of ended isolated test; no gameplay edits'
    manifest_path = folder / 'session.json'
    def write_manifest():
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    write_manifest()
    if args.prepare_only:
        print(json.dumps(manifest), flush=True)
        return
    client_process = None
    relay = None
    thread = None
    try:
        with RustServer(args.server, save, runtime / 'ArcaneVerified.exe', runtime / 'field',
                        folder / 'server.log', port=0) as server:
            relay = Relay(('127.0.0.1', server.port), folder)
            thread = threading.Thread(target=relay.serve_forever, name='test-loopback-relay', daemon=True)
            thread.start()
            client_process = subprocess.Popen([str(runtime / 'ArcaneLocal.exe'), 'online', '127.0.0.2'],
                                              cwd=runtime)
            manifest.update(pid=client_process.pid, server_pid=server.process.pid,
                            server_port=server.port, ready=server.ready)
            write_manifest()
            print(json.dumps(manifest), flush=True)
            deadline = time.monotonic() + args.minutes * 60
            try:
                # Reuse the real launcher's application startup repair. It
                # targets only this Popen PID and revalidates its path/HWND.
                check_startup_window(client_process, runtime / 'ArcaneLocal.exe',
                    dict(version=1, width=1280, height=960, mode='windowed'),
                    lambda text: print(text, flush=True), health_check=server.ensure_alive)
                while client_process.poll() is None:
                    server.ensure_alive()
                    if (folder / 'STOP').exists() or time.monotonic() >= deadline:
                        manifest['stop_reason'] = 'stop_file' if (folder / 'STOP').exists() else 'deadline'
                        break
                    time.sleep(.25)
            finally:
                if client_process.poll() is None:
                    client_process.terminate()
                    try:
                        client_process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        client_process.kill()
                        client_process.wait(timeout=5)
                manifest['client_exit_code'] = client_process.returncode
                relay.stopping.set()
                relay.shutdown()
                thread.join(timeout=2)
                relay.server_close()
                # Stop new connections before requesting the Rust shutdown.
    finally:
        manifest['ended'] = datetime.now().isoformat()
        write_manifest()
    print(json.dumps(dict(ended=manifest['ended'], client_exit_code=manifest.get('client_exit_code'))), flush=True)


if __name__ == '__main__':
    main()
