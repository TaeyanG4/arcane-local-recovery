"""Repair a collapsed startup window only when the human launches the game.

The archived client can finish DirectDraw initialization while its actual HWND
still has a zero-height client area. This launcher-side workaround leaves the
800x600 renderer, input patch and executable unchanged. Importing this module
does not inspect or manipulate windows.
"""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path
import struct
import time


@dataclass(frozen=True)
class WindowState:
    hwnd: int
    width: int
    height: int
    minimized: bool
    ready: bool


class StartupGuard:
    """One repair after a stable, initialized, non-minimized collapsed HWND."""
    def __init__(self):
        self.since = None
        self.candidate = None
        self.done = False

    def observe(self, state, now):
        if self.done:
            return False
        if state is None or not state.ready or state.minimized:
            self.since = self.candidate = None
            return False
        candidate = (state.hwnd, state.width, state.height)
        if self.candidate != candidate or self.since is None:
            self.candidate, self.since = candidate, now
        if now - self.since < 1.0:
            return False
        self.done = True
        return state.width <= 160 or state.height < 64


class Win32ClientWindow:
    def __init__(self, pid, exe):
        self.pid = pid
        self.user = c.WinDLL('user32', use_last_error=True)
        self.kernel = c.WinDLL('kernel32', use_last_error=True)
        def bind(dll, name, args, result):
            fn = getattr(dll, name); fn.argtypes = args; fn.restype = result
            return fn
        k, u = self.kernel, self.user
        bind(k, 'OpenProcess', [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
        bind(k, 'CloseHandle', [w.HANDLE], w.BOOL)
        bind(k, 'QueryFullProcessImageNameW', [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)], w.BOOL)
        bind(k, 'ReadProcessMemory', [w.HANDLE, c.c_void_p, c.c_void_p, c.c_size_t, c.POINTER(c.c_size_t)], w.BOOL)
        self.callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        bind(u, 'EnumWindows', [self.callback, w.LPARAM], w.BOOL)
        bind(u, 'GetWindowThreadProcessId', [w.HWND, c.POINTER(w.DWORD)], w.DWORD)
        bind(u, 'GetClassNameW', [w.HWND, w.LPWSTR, c.c_int], c.c_int)
        bind(u, 'GetClientRect', [w.HWND, c.POINTER(w.RECT)], w.BOOL)
        bind(u, 'IsIconic', [w.HWND], w.BOOL)
        bind(u, 'GetWindowLongW', [w.HWND, c.c_int], w.LONG)
        bind(u, 'GetMenu', [w.HWND], w.HMENU)
        bind(u, 'MonitorFromWindow', [w.HWND, w.DWORD], w.HANDLE)
        bind(u, 'GetMonitorInfoW', [w.HANDLE, c.c_void_p], w.BOOL)
        bind(u, 'GetDpiForWindow', [w.HWND], w.UINT)
        bind(u, 'AdjustWindowRectExForDpi', [c.POINTER(w.RECT), w.DWORD, w.BOOL, w.DWORD, w.UINT], w.BOOL)
        bind(u, 'SetWindowPos', [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT], w.BOOL)
        bind(u, 'SetThreadDpiAwarenessContext', [w.HANDLE], w.HANDLE)
        self.handle = k.OpenProcess(0x1010, False, pid)  # query + read only
        if not self.handle:
            raise OSError(c.get_last_error(), 'Cannot inspect launched client')
        try:
            name = c.create_unicode_buffer(32768); size = w.DWORD(len(name))
            self.check(k.QueryFullProcessImageNameW(self.handle, 0, name, c.byref(size)))
            if Path(name.value).resolve() != Path(exe).resolve():
                raise ValueError('Unexpected client process path')
        except BaseException:
            self.close()
            raise

    @staticmethod
    def check(ok):
        if not ok:
            raise OSError(c.get_last_error(), 'Window startup diagnostic failed')

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    @contextmanager
    def physical_pixels(self):
        previous = self.user.SetThreadDpiAwarenessContext(w.HANDLE(-4))
        self.check(previous)
        try:
            yield
        finally:
            self.user.SetThreadDpiAwarenessContext(previous)

    def owns(self, hwnd):
        pid = w.DWORD(); name = c.create_unicode_buffer(128)
        self.user.GetWindowThreadProcessId(hwnd, c.byref(pid))
        self.user.GetClassNameW(hwnd, name, len(name))
        return pid.value == self.pid and name.value == 'MyNewClass'

    def read_dword(self, address):
        data = c.create_string_buffer(4); count = c.c_size_t()
        self.check(self.kernel.ReadProcessMemory(self.handle, address, data, 4, c.byref(count)))
        self.check(count.value == 4)
        return struct.unpack('<I', data.raw)[0]

    def snapshot(self):
        matches = []
        @self.callback
        def found(hwnd, _):
            if self.owns(hwnd):
                matches.append(hwnd)
            return True
        self.check(self.user.EnumWindows(found, 0))
        if len(matches) != 1:
            return None
        hwnd = matches[0]
        with self.physical_pixels():
            rect = w.RECT()
            self.check(self.user.GetClientRect(hwnd, c.byref(rect)))
        # Audited fixed-base client: DirectDraw initialized, startup finished,
        # UI allocated, and renderer owner HWND matches the enumerated window.
        ready = (self.read_dword(0x581770) == 1 and
                 self.read_dword(0x58cd2c) == 1 and
                 self.read_dword(0x5847fc) != 0 and
                 self.read_dword(0x582cd8) == hwnd)
        return WindowState(hwnd, rect.right, rect.bottom, bool(self.user.IsIconic(hwnd)), ready)

    def restore(self, state, settings):
        # Revalidate immediately; a destroyed/reused HWND must never be resized.
        current = self.snapshot()
        if (current is None or current.hwnd != state.hwnd or not current.ready or
                current.minimized or (current.width > 160 and current.height >= 64)):
            return None
        class MonitorInfo(c.Structure):
            _fields_ = [('size', w.DWORD), ('monitor', w.RECT), ('work', w.RECT), ('flags', w.DWORD)]
        with self.physical_pixels():
            info = MonitorInfo(); info.size = c.sizeof(info)
            monitor = self.user.MonitorFromWindow(state.hwnd, 2)
            self.check(self.user.GetMonitorInfoW(monitor, c.byref(info)))
            area = info.monitor if settings['mode'] == 'borderless' else info.work
            width, height = settings['width'], settings['height']
            if settings['mode'] == 'borderless':
                width, height = area.right - area.left, area.bottom - area.top
            rect = w.RECT(0, 0, width, height)
            style = self.user.GetWindowLongW(state.hwnd, -16) & 0xffffffff
            exstyle = self.user.GetWindowLongW(state.hwnd, -20) & 0xffffffff
            dpi = self.user.GetDpiForWindow(state.hwnd)
            self.check(dpi)
            self.check(self.user.AdjustWindowRectExForDpi(c.byref(rect), style,
                       bool(self.user.GetMenu(state.hwnd)), exstyle, dpi))
            outer_w, outer_h = rect.right - rect.left, rect.bottom - rect.top
            x = max(area.left, area.left + (area.right - area.left - outer_w) // 2)
            y = max(area.top, area.top + (area.bottom - area.top - outer_h) // 2)
            self.check(self.user.SetWindowPos(state.hwnd, None, x, y, outer_w, outer_h, 0x4014))
        # ASYNCWINDOWPOS avoids waiting on a stalled game UI thread.
        return width, height  # NOZORDER | NOACTIVATE; never unminimize


def check_startup_window(process, exe, settings, log, *, api_factory=Win32ClientWindow,
                         clock=time.monotonic, sleep=time.sleep, health_check=None):
    """Called only for the process just created by the user's launcher."""
    api = None
    try:
        api = api_factory(process.pid, exe)
        guard = StartupGuard(); deadline = clock() + 30
        expected = None; repaired_at = None
        while process.poll() is None and clock() < deadline:
            if health_check is not None:
                health_check()
            state = api.snapshot()
            if repaired_at is not None:
                if state and (state.width, state.height) == expected:
                    log(f'window_recovered client={state.width}x{state.height}')
                    return
                if clock() - repaired_at >= 2:
                    log(f'window_repair_unconfirmed expected={expected} observed={state}')
                    return
            elif guard.observe(state, clock()):
                log(f'window_collapsed client={state.width}x{state.height} ready={state.ready}')
                expected = api.restore(state, settings)
                if expected is None:
                    log('window_repair_skipped state_changed')
                    return
                repaired_at = clock()
            elif guard.done:
                log(f'window_ready client={state.width}x{state.height}')
                return
            sleep(0.25)
        log('window_startup_check_finished without_repair')
    except (OSError, ValueError, AttributeError) as exc:
        log(f'window_startup_check_unavailable {type(exc).__name__}: {exc}')
    finally:
        if api is not None:
            api.close()
