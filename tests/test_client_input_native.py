"""Follow v7 input into original cursor, field polling and movement code.

The original executable runs only in isolated Unicorn memory. Win32, MFC,
terrain queries and the post-action path are explicit fixture boundaries.
"""
import math
import unittest

from native_codec import ARC, BUF, OBJ
from test_client_input import InputFixture, MAIN_HWND
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP


def wrapper_logical_point(physical, window_origin, viewport_origin, viewport_size):
    """Model cnc-ddraw v7.1 fake_WndProc/fake_GetCursorPos while locked.

    The wrapper uses (logical size - 1) / (viewport size - 1), then roundf.
    This model is a boundary assumption; the wrapper itself is not emulated.
    """
    result = []
    for pixel, origin, adjust, extent, logical_extent in zip(
        physical, window_origin, viewport_origin, viewport_size, (800, 600)
    ):
        relative = max(pixel - origin - adjust, 0)
        converted = math.floor(relative * (logical_extent - 1) / (extent - 1) + 0.5)
        result.append(min(converted, logical_extent - 1))
    return tuple(result)


class NativeInputFixture(InputFixture):
    def __init__(self, field_top=0):
        super().__init__(native_field_poll=True, native_tick=True, native_buttons=True)
        c = self.c
        self.screen_point = (700, 350 + field_top)
        self.action_codes = []
        self.action_targets = []
        self.cursor_polls = 0
        self.field_polls = 0
        self.tick_returns = 0
        self.player = BUF + 0x4000
        self.terrain = BUF + 0x9000
        self.cursor = BUF + 0x1000
        c.put(0x58ccc0, self.player)
        c.put(0x58cce4, self.terrain)
        c.put(0x583d14, self.cursor)
        c.put(0x583d3c, BUF + 0x3000)
        c.put(0x58cc84, BUF + 0x6000)
        c.put(0x583dcc, 1)
        c.put(self.player + 0x4584, 0x4c, 1)
        c.put(self.player + 0x66, 1, 2)
        c.put(OBJ + 0x124, -1)
        c.put(OBJ + 0x128, -1)
        c.put(OBJ + 0x12c, -1)
        c.put(0x58ccb0, 0)
        c.put(0x583d88, 0)
        c.put(OBJ + 0x114, 0x7fffffff)
        c.put(ARC + 0xbc, field_top)

        def cursor_pos(uc, pc, size, unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            point = c.get(sp + 4)
            c.put(point, self.screen_point[0])
            c.put(point + 4, self.screen_point[1])
            self.cursor_polls += 1
            c.ret(4, 1)

        def client_to_screen(uc, pc, size, unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            assert c.get(sp + 4) == MAIN_HWND
            # cnc-ddraw's fake_ClientToScreen leaves a main-HWND point alone.
            c.ret(8, 1)

        for iat, handler in ((0x50e618, cursor_pos), (0x50e60c, client_to_screen)):
            address = 0x50dd00 + (iat & 0xff)
            c.put(iat, address)
            c.uc.hook_add(UC_HOOK_CODE, handler, begin=address, end=address)

        def stub(address, cleanup=0, value=0):
            c.uc.hook_add(UC_HOOK_CODE, lambda *args: c.ret(cleanup, value),
                          begin=address, end=address)

        for address, cleanup, value in (
            (0x49dd10, 8, 0), (0x48c0c0, 0, 0), (0x42a010, 4, 0),
            (0x4eed58, 0, 0), (0x49ddc0, 4, 0),
            (0x460df0, 0, 0), (0x460e00, 0, 0),
            (0x4817c0, 4, 1), (0x478520, 0, 0),
            (0x477f60, 0, 0), (0x475350, 4, 0),
        ):
            stub(address, cleanup, value)

        def code(uc, pc, size, unused):
            if pc == 0x430b10:
                self.field_polls += 1
            elif pc == 0x47bcf0:
                sp = uc.reg_read(UC_X86_REG_ESP)
                self.action_codes.append(c.get(sp + 4))
            elif pc == 0x47bf90:
                sp = uc.reg_read(UC_X86_REG_ESP)
                self.action_targets.append(tuple(c.get(sp + 4 + i * 4) for i in range(3)))
            elif pc == 0x47aaac:
                # Stop player simulation after native movement action selection.
                uc.reg_write(UC_X86_REG_EIP, 0x47ade0)
            elif pc == 0x4b79b4:
                # The remaining field tick is renderer/world work unrelated to
                # its native cursor poll; run the tick's own early-return path.
                self.tick_returns += 1
                uc.reg_write(UC_X86_REG_EIP, 0x4b8000)

        for address in (0x430b10, 0x47bcf0, 0x47bf90, 0x47aaac, 0x4b79b4):
            c.uc.hook_add(UC_HOOK_CODE, code, begin=address, end=address)

        def set_rect(uc, pc, size, unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            dest = c.get(sp + 4)
            for i in range(4):
                c.put(dest + i * 4, c.get(sp + 8 + i * 4))
            c.ret(20, 1)

        def copy_rect(uc, pc, size, unused):
            sp = uc.reg_read(UC_X86_REG_ESP)
            c.uc.mem_write(c.get(sp + 4), bytes(c.uc.mem_read(c.get(sp + 8), 16)))
            c.ret(8, 1)

        for iat, handler in ((0x50e624, set_rect), (0x50e644, copy_rect)):
            address = 0x50dc00 + (iat & 0xff)
            c.put(iat, address)
            c.uc.hook_add(UC_HOOK_CODE, handler, begin=address, end=address)


class NativeInputTests(unittest.TestCase):
    def test_right_drag_enters_native_cursor_poll_and_action_selection(self):
        f = NativeInputFixture()
        f.keys[2] = 0x8000
        f.message(0x204, 700, 350)
        self.assertEqual((f.c.get(OBJ + 0xe4), f.c.get(OBJ + 0x3c)), (1, 1))
        f.tick()
        self.assertEqual(f.field_polls, 1)
        self.assertEqual(f.cursor_polls, 1)
        self.assertIn(9, f.action_codes)
        self.assertEqual(f.action_targets, [(700, 0, 0)])
        self.assertEqual(f.c.get(f.player + 0x3ca0), 1)
        self.assertEqual(bytes(f.c.uc.mem_read(f.player + 0x3864, 1)), b'\x09')
        self.assertEqual(f.tick_returns, 1)

        f.keys[2] = 0
        f.message(0x205, 700, 350)
        self.assertEqual(f.c.get(OBJ + 0xe4), 0)
        after_up = len(f.action_codes)
        f.screen_point = (550, 300)
        f.tick()
        self.assertEqual(len(f.action_codes), after_up)
        self.assertEqual(f.cursor_polls, after_up)

    def test_capture_loss_while_held_then_focus_loss(self):
        f = NativeInputFixture()
        f.keys[2] = 0x8000
        f.message(0x204, 700, 350)
        f.tick()
        f.capture = 0x9999
        f.screen_point = (600, 300)
        f.tick()
        self.assertEqual(f.action_targets[-1], (600, 0, 0))
        self.assertEqual(f.capture, 0x9999)
        self.assertEqual(f.c.get(OBJ + 0xe4), 1)
        f.active = 0
        f.screen_point = (500, 250)
        f.tick()
        self.assertEqual(f.c.get(OBJ + 0xe4), 0)
        self.assertEqual(f.capture, 0x9999)
        self.assertEqual(len(f.action_codes), 2)

    def test_consumed_up_is_recovered_by_next_tick(self):
        f = NativeInputFixture()
        f.keys[2] = 0x8000
        f.message(0x204, 700, 350)
        f.tick()
        f.keys[2] = 0
        # An overlay consumed WM_RBUTTONUP, so no field up handler runs.
        f.tick()
        self.assertEqual((f.c.get(OBJ + 0xe4), f.c.get(OBJ + 0x3c)), (0, 0))
        self.assertEqual(f.capture, 0)
        self.assertEqual(len(f.action_codes), 1)
        f.screen_point = (500, 250)
        f.tick()
        self.assertEqual(len(f.action_codes), 1)

    def test_nonzero_field_top_reaches_native_cursor_path(self):
        f = NativeInputFixture(field_top=24)
        f.keys[2] = 0x8000
        self.assertEqual(f.message(0x204, 700, 374)[3], (700, 350))
        f.tick()
        self.assertEqual(f.action_targets, [(724, 24, 0)])
        self.assertEqual(f.cursor_polls, 1)

    def test_wrapper_modes_feed_the_same_logical_native_input(self):
        cases = (
            ('native', (10, 20), (0, 0), (800, 600)),
            ('enlarged', (100, 80), (0, 0), (1280, 960)),
            ('borderless', (0, 0), (240, 0), (1440, 1080)),
        )
        for name, origin, viewport, size in cases:
            with self.subTest(mode=name):
                f = NativeInputFixture()
                f.keys[2] = 0x8000
                physical = tuple(origin[i] + viewport[i] + round((700, 350)[i] *
                                 (size[i] - 1) / ((800, 600)[i] - 1)) for i in (0, 1))
                logical = wrapper_logical_point(physical, origin, viewport, size)
                self.assertEqual(logical, (700, 350))
                f.screen_point = logical  # fake_GetCursorPos, already normalized
                self.assertEqual(f.message(0x204, *logical)[3], logical)
                f.tick()
                self.assertEqual(f.action_targets, [(700, 0, 0)])
                lower_right = tuple(origin[i] + viewport[i] + size[i] - 1 for i in (0, 1))
                self.assertEqual(wrapper_logical_point(lower_right, origin, viewport, size),
                                 (799, 599))


if __name__ == '__main__':
    unittest.main(verbosity=2)
