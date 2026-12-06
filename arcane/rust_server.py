"""Build and own the Rust server process; this module never starts the game."""
import json
from pathlib import Path
import queue
import shutil
import subprocess
import threading

ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def build_server(root=ROOT):
    """Always ask Cargo to check freshness before using a release executable."""
    root = Path(root).resolve()
    cargo = shutil.which('cargo')
    if cargo is None:
        raise RuntimeError('Rust/Cargo is required. See docs/user/installation.md.')
    target = root / 'arcane/rust/target'
    result = subprocess.run([
        cargo, 'build', '--locked', '--release', '--bin', 'arcane-server',
        '--message-format=json-render-diagnostics',
        '--manifest-path', str(root / 'arcane/rust/Cargo.toml'),
        '--target-dir', str(target),
    ], cwd=root, check=False, creationflags=NO_WINDOW, stdout=subprocess.PIPE,
        text=True, encoding='utf-8')
    if result.returncode:
        raise RuntimeError('Rust server build failed; the game was not started.')
    binary = None
    for line in result.stdout.splitlines():
        artifact = json.loads(line)
        if (artifact.get('reason') == 'compiler-artifact' and
                artifact.get('target', {}).get('name') == 'arcane-server' and
                artifact.get('executable')):
            binary = Path(artifact['executable'])
    if binary is None or not binary.is_file():
        raise RuntimeError('Cargo did not produce the Rust server executable.')
    return binary


class RustServer:
    """Keep stdin alive until shutdown, and release the child on every failure."""

    def __init__(self, binary, save, runtime, fields, log_path, *, port=6100,
                 startup_timeout=30, shutdown_timeout=10):
        self.path = Path(save).resolve()
        self.log_path = Path(log_path).resolve()
        self.shutdown_timeout = shutdown_timeout
        self.process = None
        self.reader = None
        self.closed = False
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_stream = self.log_path.open('ab')
        try:
            self.process = subprocess.Popen([
                str(Path(binary).resolve()), 'serve', '--save', str(self.path),
                '--port', str(port), '--runtime', str(Path(runtime).resolve()),
                '--fields', str(Path(fields).resolve()),
            ], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self.log_stream, creationflags=NO_WINDOW)
            ready = queue.Queue(maxsize=1)

            def read_ready():
                try:
                    ready.put(self.process.stdout.readline(65537))
                except (OSError, ValueError) as exc:
                    ready.put(exc)

            self.reader = threading.Thread(target=read_ready, name='rust-server-ready', daemon=True)
            self.reader.start()
            try:
                line = ready.get(timeout=startup_timeout)
            except queue.Empty as exc:
                raise RuntimeError(f'Rust server startup timed out. See {self.log_path}') from exc
            if not isinstance(line, bytes) or not line.endswith(b'\n') or len(line) > 65536:
                raise RuntimeError(f'Rust server did not report readiness. See {self.log_path}')
            try:
                self.ready = json.loads(line)
            except (ValueError, UnicodeError) as exc:
                raise RuntimeError('Invalid Rust server startup response.') from exc
            if not isinstance(self.ready, dict):
                raise RuntimeError('Invalid Rust server startup response.')
            actual_port = self.ready.get('listening')
            startup = self.ready.get('startup')
            if (self.ready.get('world_ready') is not True or
                    type(actual_port) is not int or not 1 <= actual_port <= 65535 or
                    (port != 0 and actual_port != port) or
                    not isinstance(startup, dict) or not isinstance(startup.get('backup'), str) or
                    not isinstance(self.ready.get('client_features'), dict)):
                raise RuntimeError('Rust server is missing a world listener or startup backup.')
            self.port = actual_port
            self.backup = Path(startup['backup'])
            if not self.backup.is_file():
                raise RuntimeError('Rust server startup backup is missing.')
            self.ensure_alive()
        except BaseException as exc:
            try:
                self.close()
            except Exception as cleanup_error:
                exc.add_note(str(cleanup_error))
            raise

    def ensure_alive(self):
        code = self.process.poll()
        if code is not None:
            raise RuntimeError(f'Rust server stopped (exit {code}). See {self.log_path}')

    def close(self):
        if self.closed:
            return
        self.closed = True
        forced = False
        process = self.process
        try:
            if process is not None:
                if process.poll() is None:
                    try:
                        process.stdin.write(b'shutdown\n')
                        process.stdin.flush()
                    except (BrokenPipeError, OSError):
                        pass
                try:
                    process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
                try:
                    process.wait(timeout=self.shutdown_timeout)
                except subprocess.TimeoutExpired:
                    forced = True
                    process.kill()
                    process.wait(timeout=5)
                if self.reader is not None:
                    self.reader.join(timeout=5)
                process.stdout.close()
        finally:
            self.log_stream.close()
        if forced:
            raise RuntimeError(f'Rust server shutdown timed out; child stopped. See {self.log_path}')
        if process is not None and process.returncode:
            raise RuntimeError(f'Rust server exited with {process.returncode}. See {self.log_path}')

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, traceback):
        try:
            self.close()
        except Exception as cleanup_error:
            if exc is None:
                raise
            exc.add_note(str(cleanup_error))
