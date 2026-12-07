"""Version 1.7.0: bank runtime gate and legacy launcher supervision."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from arcane import launch_local, rust_server
from arcane.arcane_protocol import frame
from arcane.character_store import CharacterStore, SaveError, SaveLease
from arcane.field_catalog import FIELD_DIR
from arcane.world_protocol import character_list
from prepare_runtime import SOURCE, build_client
from test_rust_store import APPEARANCE, LOGIN, receive
from test_rust_server import TCPComparisonStore, expected_selection


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root/'runtime').mkdir()
        (self.root/'runtime/ArcaneLocal.exe').write_bytes(b'never executed')
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.object(launch_local, 'ROOT', self.root))
        self.stack.enter_context(patch.object(sys, 'argv', ['launcher']))
        for name in ('verify_input_patch', 'verify_dialog_patch', 'verify_native_off',
                     'verify_arrival_off', 'verify_shop_patch', 'verify_shop_off', 'verify_sell_patch', 'verify_potion_patch', 'verify_position_patch', 'verify_projectile_patch', 'verify_arrow_patch', 'verify_loot_shop_patch', 'verify_vitals_patch', 'verify_equipment_sale_patch', 'verify_frontier_patch', 'verify_infected_patch', 'verify_casters_patch','verify_pashat_patch','verify_ice_patch','verify_bank_patch'):
            self.stack.enter_context(patch.object(launch_local, name))
        self.build = self.stack.enter_context(patch.object(launch_local, 'build_server', return_value='server.exe'))
        self.image = self.stack.enter_context(patch.object(launch_local, 'verify_windows_image'))
        self.server_type = self.stack.enter_context(patch.object(launch_local, 'RustServer'))
        self.server = self.server_type.return_value.__enter__.return_value
        self.server.ready = {'client_features': dict(dialogue=True, arrival=True, shop=True, sell=True, potions=True, positions=True, projectiles=True, arrows=True, loot_shop=True, regional=True, vitals=True,archery=True,stack_transfers=True,power_armor=True,detect_enemy=True,equipment_sale=True,sight=True,mobility=True,frontier=True,infected=True,casters=True,pashat=True,ice=True,bank=True)}
        self.server.ready['startup'] = {'migration': {'to_version': 13}}
        self.server.path = self.root/'saves/arcane.sqlite3'
        self.server.backup = self.root/'backup.sqlite3'
        self.settings = self.stack.enter_context(patch.object(launch_local, 'apply_settings',
            return_value=dict(width=1280, height=960, mode='windowed')))
        self.window = self.stack.enter_context(patch.object(launch_local, 'check_startup_window'))
        self.spawn = self.stack.enter_context(patch.object(launch_local.subprocess, 'Popen'))
        self.client = self.spawn.return_value
        self.client.pid = 123
        self.client.wait.return_value = 0
        self.client.poll.return_value = 0

    def test_normal_exit_and_all_supported_rollback_modes(self):
        for flag, level in ((None, 18), ('--bank-off',17), ('--ice-off',16), ('--pashat-off',15), ('--casters-off',14), ('--infected-off',13), ('--frontier-off',12), ('--equipment-sale-off',11), ('--vitals-off', 10), ('--regional-off', 9), ('--loot-shop-off', 8), ('--arrows-off', 7), ('--projectiles-off', 6), ('--positions-off', 5), ('--mp-shop-off', 4), ('--sell-off', 3), ('--shop-off', 2),
                            ('--arrival-off', 1), ('--native-off', 0)):
            with self.subTest(flag=flag):
                sys.argv = ['launcher'] + ([flag] if flag else [])
                self.server.ready['startup']['migration']['to_version'] = 13 if level >= 10 else 12 if level >= 8 else 7
                self.server.ready['client_features'] = dict(dialogue=level>=1,
                    arrival=level>=2, shop=level>=3, sell=level>=4)
                if level>=5: self.server.ready['client_features']['potions']=True
                if level>=6: self.server.ready['client_features']['positions']=True
                if level>=7: self.server.ready['client_features']['projectiles']=True
                if level>=8: self.server.ready['client_features']['arrows']=True
                if level>=9: self.server.ready['client_features']['loot_shop']=True
                if level>=10: self.server.ready['client_features']['regional']=True
                if level>=11: self.server.ready['client_features'].update(vitals=True,archery=True,stack_transfers=True,power_armor=True,detect_enemy=True)
                if level>=12: self.server.ready['client_features'].update(equipment_sale=True,sight=True,mobility=True)
                if level>=13: self.server.ready['client_features'].update(frontier=True)
                if level>=14: self.server.ready['client_features'].update(infected=True)
                if level>=15: self.server.ready['client_features'].update(casters=True)
                if level>=16: self.server.ready['client_features'].update(pashat=True)
                if level>=17: self.server.ready['client_features'].update(ice=True)
                if level>=18: self.server.ready['client_features'].update(bank=True)
                self.assertEqual(launch_local.main(), 0)
                self.spawn.assert_called_with([str(self.root/'runtime/ArcaneLocal.exe'),
                    'online', '127.0.0.1'], cwd=self.root/'runtime')
                self.assertIs(self.window.call_args.kwargs['health_check'], self.server.ensure_alive)
                self.server_type.return_value.__exit__.assert_called_with(None, None, None)
        self.client.terminate.assert_not_called()

    def test_build_failure_and_server_failure_never_launch_client(self):
        for target in (self.build, self.server_type):
            target.side_effect = RuntimeError('startup refused')
            with self.assertRaisesRegex(RuntimeError, 'startup refused'):
                launch_local.main()
            self.spawn.assert_not_called()
            self.settings.assert_not_called()
            target.side_effect = None

    def test_invalid_windows_image_refuses_before_server_save_or_client(self):
        self.image.side_effect = RuntimeError('Windows rejected the client executable: 193')
        with self.assertRaisesRegex(RuntimeError, '193'):
            launch_local.main()
        self.build.assert_not_called()
        self.server_type.assert_not_called()
        self.settings.assert_not_called()
        self.spawn.assert_not_called()

    def test_client_start_failure_and_window_failure_close_server(self):
        self.spawn.side_effect = OSError('client start failed')
        with self.assertRaises(OSError): launch_local.main()
        self.server_type.return_value.__exit__.assert_called_once()
        self.spawn.side_effect = None
        self.client.poll.return_value = None
        self.window.side_effect = RuntimeError('window callback failed')
        with self.assertRaises(RuntimeError): launch_local.main()
        self.client.terminate.assert_called_once()
        self.assertEqual(self.server_type.return_value.__exit__.call_count, 2)

    def test_server_loss_and_interrupt_stop_only_the_owned_client(self):
        self.client.poll.return_value = None
        self.server.ensure_alive.side_effect = [None, RuntimeError('server lost')]
        with self.assertRaisesRegex(RuntimeError, 'server lost'): launch_local.main()
        self.client.terminate.assert_called_once()
        self.server.ensure_alive.side_effect = None
        self.client.wait.side_effect = [KeyboardInterrupt(), 0]
        self.assertEqual(launch_local.main(), 1)
        self.assertEqual(self.client.terminate.call_count, 2)

    def test_wrong_runtime_features_refuse_client_and_release_server(self):
        self.server.ready['client_features']['sell'] = False
        with self.assertRaisesRegex(RuntimeError, 'features'): launch_local.main()
        self.spawn.assert_not_called()
        self.server_type.return_value.__exit__.assert_called_once()

    def test_unresponsive_owned_client_is_killed_and_joined(self):
        self.client.poll.return_value = None
        self.client.wait.side_effect = [subprocess.TimeoutExpired('client', 5), 0]
        launch_local.stop_client(self.client)
        self.client.terminate.assert_called_once()
        self.client.kill.assert_called_once()


class RustProcessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_missing_toolchain_or_failed_build_never_uses_stale_executable(self):
        binary = self.root/'arcane/rust/target/release'/('arcane-server.exe' if os.name=='nt' else 'arcane-server')
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'stale')
        with patch.object(rust_server.shutil, 'which', return_value=None), \
                patch.object(rust_server.subprocess, 'run') as build:
            with self.assertRaisesRegex(RuntimeError, 'Cargo'): rust_server.build_server(self.root)
            build.assert_not_called()
        with patch.object(rust_server.shutil, 'which', return_value='cargo'), \
                patch.object(rust_server.subprocess, 'run', return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(RuntimeError, 'build failed'): rust_server.build_server(self.root)

    def start_stub(self, script, **options):
        real_popen = subprocess.Popen
        def spawn(args, **kwargs):
            self.child = real_popen([sys.executable, '-u', '-c', script], **kwargs)
            return self.child
        with patch.object(rust_server.subprocess, 'Popen', side_effect=spawn):
            return rust_server.RustServer(sys.executable, self.root/'save', self.root/'client',
                self.root/'fields', self.root/'server.log', startup_timeout=0.5,
                shutdown_timeout=0.5, **options)

    def test_exit_invalid_and_oversized_readiness_reap_child(self):
        for output in ('', 'not-json', '[]', '{"world_ready":false}', 'x'*65537):
            with self.subTest(output=output[:30]):
                script = "print('x'*65537,flush=True)" if len(output)>65536 else 'print('+repr(output)+',flush=True)'
                with self.assertRaises(RuntimeError): self.start_stub(script)
                self.assertIsNotNone(self.child.poll())

    def test_readiness_timeout_kills_unresponsive_child(self):
        with self.assertRaisesRegex(RuntimeError, 'timed out'):
            self.start_stub('import time; time.sleep(30)')
        self.assertIsNotNone(self.child.poll())

    def test_shutdown_timeout_reaps_child_and_reports_failure(self):
        backup = self.root/'backup'; backup.write_bytes(b'fixture')
        ready = dict(world_ready=True, listening=6100, startup=dict(backup=str(backup)),
            client_features=dict(dialogue=True, arrival=True, shop=True, sell=True))
        server = self.start_stub('import time; print('+repr(json.dumps(ready))+',flush=True); time.sleep(30)')
        with self.assertRaisesRegex(RuntimeError, 'shutdown timed out'): server.close()
        self.assertIsNotNone(self.child.poll())
        server.close()


class RustLauncherIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.binary = root/'arcane/rust/target/debug'/('arcane-server.exe' if os.name=='nt' else 'arcane-server')
        if not cls.binary.is_file() or not (SOURCE/'Main.exe').is_file() or not (FIELD_DIR/'K07.fld').is_file():
            raise unittest.SkipTest('built Rust server and preserved original assets required')
        cls.assets = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.assets.cleanup)
        cls.runtime = Path(cls.assets.name)/'client.exe'
        cls.runtime.write_bytes(build_client((SOURCE/'Main.exe').read_bytes())[0])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.save = self.root/'save.sqlite3'

    def start(self, port=0):
        return rust_server.RustServer(self.binary, self.save, self.runtime, FIELD_DIR,
            self.root/'server.log', port=port)

    def test_real_child_backup_tcp_world_and_shutdown_with_live_connection(self):
        store = TCPComparisonStore(self.save)
        store.create(0, '실행검사', APPEARANCE)
        with self.start() as server:
            child = server.process
            with self.assertRaises(SaveError):
                with SaveLease(self.save): pass
            self.assertTrue(server.backup.is_file())
            sock = socket.create_connection(('127.0.0.1', server.port), timeout=3)
            self.addCleanup(sock.close)
            receive(sock)
            sock.sendall(LOGIN)
            self.assertEqual(receive(sock), expected_selection(store))
            sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
            self.assertTrue(receive(sock))
        self.assertEqual(child.returncode, 0)
        while sock.recv(65536): pass  # Drain the remaining world-entry frames before EOF.
        with SaveLease(self.save): pass
        with self.start() as reopened:
            self.assertNotEqual(reopened.backup, server.backup)

    def test_occupied_port_refuses_before_save_creation(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0)); occupied.listen()
            with self.assertRaisesRegex(RuntimeError, 'readiness'):
                self.start(occupied.getsockname()[1])
        self.assertFalse(self.save.exists())

    def test_existing_save_lease_refuses_and_can_retry(self):
        CharacterStore(self.save)
        before = self.save.read_bytes()
        with SaveLease(self.save):
            with self.assertRaises(RuntimeError): self.start()
        self.assertEqual(self.save.read_bytes(), before)
        with self.start(): pass
