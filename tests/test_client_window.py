"""Startup repair lifecycle and Win32 boundary tests; never operate a real HWND."""
from contextlib import nullcontext
from dataclasses import replace
import unittest
from unittest.mock import Mock
from ctypes import wintypes as w

from arcane.client_window import StartupGuard, WindowState, Win32ClientWindow, check_startup_window


COLLAPSED = WindowState(123, 120, 0, False, True)
SETTINGS = dict(width=1280, height=960, mode='windowed')


class Clock:
    now = 0.0
    def __call__(self): return self.now
    def sleep(self, seconds): self.now += seconds


class WindowStartupTests(unittest.TestCase):
    def test_initialization_hwnd_change_and_minimize_reset_stability(self):
        guard = StartupGuard()
        self.assertFalse(guard.observe(COLLAPSED, 0))
        self.assertFalse(guard.observe(replace(COLLAPSED, ready=False), 2))
        self.assertFalse(guard.observe(COLLAPSED, 3))
        self.assertFalse(guard.observe(replace(COLLAPSED, hwnd=124), 3.5))
        self.assertFalse(guard.observe(replace(COLLAPSED, minimized=True), 5))
        self.assertFalse(guard.observe(COLLAPSED, 6))
        self.assertFalse(guard.observe(COLLAPSED, 6.99))
        self.assertTrue(guard.observe(COLLAPSED, 7))
        self.assertFalse(guard.observe(COLLAPSED, 9))

    def test_transient_healthy_size_does_not_end_startup_observation(self):
        guard = StartupGuard()
        healthy = replace(COLLAPSED, width=1280, height=960)
        self.assertFalse(guard.observe(healthy, 0))
        self.assertFalse(guard.done)
        self.assertFalse(guard.observe(COLLAPSED, 0.5))
        self.assertTrue(guard.observe(COLLAPSED, 1.5))

    def run_check(self, api, running=True):
        clock = Clock(); process = Mock(pid=42)
        process.poll.return_value = None if running else 0
        messages = []
        factory = Mock(return_value=api)
        check_startup_window(process, 'client.exe', SETTINGS, messages.append,
                             api_factory=factory, clock=clock, sleep=clock.sleep)
        api.close.assert_called_once()
        return messages, clock.now

    def test_healthy_window_and_exited_process_are_not_changed(self):
        for running in (True, False):
            api = Mock()
            api.snapshot.return_value = replace(COLLAPSED, width=1280, height=960)
            self.run_check(api, running)
            api.restore.assert_not_called()

    def test_minimized_or_uninitialized_window_is_never_changed(self):
        for state in (None, replace(COLLAPSED, minimized=True), replace(COLLAPSED, ready=False)):
            api = Mock(); api.snapshot.return_value = state
            _, elapsed = self.run_check(api)
            self.assertEqual(elapsed, 30)
            api.restore.assert_not_called()

    def test_collapsed_window_repaired_once_and_size_read_back(self):
        api = Mock(); api.snapshot.return_value = COLLAPSED
        def restore(state, settings):
            self.assertEqual(state, COLLAPSED)
            self.assertEqual(settings, SETTINGS)
            api.snapshot.return_value = replace(state, width=1280, height=960)
            return 1280, 960
        api.restore.side_effect = restore
        messages, elapsed = self.run_check(api)
        api.restore.assert_called_once()
        self.assertGreaterEqual(elapsed, 1)
        self.assertIn('window_recovered client=1280x960', messages)

    def test_failed_repair_is_not_retried_or_reported_successful(self):
        api = Mock(); api.snapshot.return_value = COLLAPSED
        api.restore.return_value = (1280, 960)
        messages, elapsed = self.run_check(api)
        api.restore.assert_called_once()
        self.assertEqual(elapsed, 3)
        self.assertTrue(any('unconfirmed' in line for line in messages))
        self.assertFalse(any('window_recovered' in line for line in messages))

    def test_inspection_failure_keeps_client_running(self):
        api = Mock(); api.snapshot.side_effect = OSError('process closed')
        messages, _ = self.run_check(api)
        api.restore.assert_not_called()
        self.assertTrue(any('unavailable' in line for line in messages))

    def test_server_health_failure_stops_diagnostic_and_releases_handle(self):
        api=Mock(); process=Mock(); process.poll.return_value=None
        health=Mock(side_effect=RuntimeError('server lost'))
        with self.assertRaisesRegex(RuntimeError,'server lost'):
            check_startup_window(process,'client.exe',SETTINGS,Mock(),
                api_factory=Mock(return_value=api),health_check=health)
        api.snapshot.assert_not_called()
        api.close.assert_called_once()

    def fake_native(self, state=COLLAPSED):
        api = Win32ClientWindow.__new__(Win32ClientWindow)
        api.snapshot = Mock(return_value=state)
        api.physical_pixels = nullcontext
        api.user = Mock()
        api.user.GetWindowLongW.side_effect = lambda hwnd, key: 0x94cf0000 if key == -16 else 0
        api.user.GetMenu.return_value = None
        api.user.GetDpiForWindow.return_value = 96
        def monitor(_, ptr):
            ptr._obj.monitor = w.RECT(0, 0, 1920, 1080)
            ptr._obj.work = w.RECT(0, 0, 1920, 1040)
            return True
        def adjust(ptr, style, menu, exstyle, dpi):
            ptr._obj.left -= 8; ptr._obj.top -= 31
            ptr._obj.right += 8; ptr._obj.bottom += 8
            return True
        api.user.GetMonitorInfoW.side_effect = monitor
        api.user.AdjustWindowRectExForDpi.side_effect = adjust
        api.user.SetWindowPos.return_value = True
        return api

    def test_native_boundary_accounts_for_borders_and_keeps_focus(self):
        api = self.fake_native()
        self.assertEqual(api.restore(COLLAPSED, SETTINGS), (1280, 960))
        api.user.SetWindowPos.assert_called_once_with(123, None, 312, 20, 1296, 999, 0x4014)

    def test_native_boundary_revalidates_window_before_mutation(self):
        for state in (None, replace(COLLAPSED, hwnd=456), replace(COLLAPSED, minimized=True),
                      replace(COLLAPSED, ready=False), replace(COLLAPSED, width=1280, height=960)):
            api = self.fake_native(state)
            self.assertIsNone(api.restore(COLLAPSED, SETTINGS))
            api.user.SetWindowPos.assert_not_called()

    def test_borderless_uses_monitor_dimensions(self):
        api = self.fake_native()
        api.user.AdjustWindowRectExForDpi.side_effect = None
        api.user.AdjustWindowRectExForDpi.return_value = True
        self.assertEqual(api.restore(COLLAPSED, dict(SETTINGS, mode='borderless')), (1920, 1080))
        api.user.SetWindowPos.assert_called_once_with(123, None, 0, 0, 1920, 1080, 0x4014)


if __name__ == '__main__':
    unittest.main(verbosity=2)
