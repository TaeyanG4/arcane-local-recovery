"""Version 1.0.0: native DOWN/response/UP menu and input lifetime regression.

Uses the original MFC and menu hit test/226 sender. Terrain/world picking is
an explicit boundary when pressing with no menu. The actual same-click NPC
reproduction is separately preserved in J656's GUI screenshots/packet trace.
"""
import struct
import unittest

from arcane import client_menu_press_patch as menu, client_vitals_patch as vitals
from arcane.arcane_protocol import cstring
from native_codec import OBJ, UC_X86_REG_EIP
from unicorn.x86_const import UC_X86_REG_ECX
import test_native_dialogue_patch as dialogue
from test_client_vitals import build_vitals_runtime
from unicorn import UC_HOOK_CODE


class MenuPressTests(unittest.TestCase):
    def fixture(self, *, patched=True, open_menu=True, field_top=0):
        f = dialogue.DialogueInputFixture(open_menu=open_menu, field_top=field_top)
        c = f.c
        if patched:
            data = build_vitals_runtime()
            c.uc.mem_map(vitals.CODE_VA, 2 * vitals.SECTION_SIZE)
            c.uc.mem_write(vitals.CODE_VA, data[vitals.CODE_RAW:])
            c.extra_code_range = (vitals.CODE_VA, 0x1701000)
            for site, old, _ in menu.sites():
                c.uc.mem_write(site, data[site - 0x400000:site - 0x400000 + len(old)])
                c.uc.ctl_remove_cache(site, site + len(old))
        # The full original menu handlers run; stop only terrain picking on a
        # world press, before unrelated uninitialized animation/terrain data.
        c.uc.hook_add(UC_HOOK_CODE,
                     lambda u,a,s,d: u.reg_write(UC_X86_REG_EIP, 0x4BC7DD),
                     begin=0x4BB6CD, end=0x4BB6CD)
        # Original field MFC map runs; unrelated main HUD controls are a sink.
        def main_control(u, a, s, d):
            if u.reg_read(UC_X86_REG_ECX) != OBJ:
                c.ret(12, 0)
        c.uc.hook_add(UC_HOOK_CODE, main_control, begin=0x4EFC37, end=0x4EFC37)
        return f

    def down(self, f, x=180, y=190):
        f.input.message(0x201, x, y + f.field_top, flags=1)

    def up(self, f, x=180, y=190):
        f.input.message(0x202, x, y + f.field_top)

    def test_menu_arriving_between_press_and_release_requires_another_click(self):
        for patched in (False, True):
            with self.subTest(patched=patched):
                f = self.fixture(patched=patched, open_menu=False)
                self.down(f)
                f.dispatch(dialogue.native_menu_open(dialogue.PLAYER_ID, dialogue.NPC_ID, '임무 수락'))
                f.outbound.clear()
                self.up(f)
                request = struct.pack('<IB', 0x226, 0) + cstring('임무 수락')
                self.assertEqual(f.outbound, [] if patched else [request])
                if patched:
                    self.assertEqual(f.c.get(f.player + 0x3FA8), 1)
                    self.assertEqual(f.c.get(OBJ + 0xE0), 0)
                    self.assertEqual(f.input.capture, 0)
                    f.click()
                    self.assertEqual(f.outbound, [request])

    def test_existing_menu_click_and_release_without_press(self):
        for top in (0, 24):
            with self.subTest(field_top=top):
                f = self.fixture(field_top=top)
                f.outbound.clear()
                self.up(f)
                self.assertEqual(f.outbound, [])
                f.click()
                self.assertEqual(len(f.outbound), 1)
                f.c.put(0x58173C, 0)  # Model the original script-completion ACK.
                self.up(f)
                self.assertEqual(len(f.outbound), 1)

    def test_press_elsewhere_or_release_outside_cancels_selection(self):
        for down, up in (((20,20),(180,190)), ((180,190),(20,20)),
                         ((180,500),(180,190))):
            with self.subTest(down=down, up=up):
                f = self.fixture()
                f.outbound.clear()
                self.down(f, *down)
                self.up(f, *up)
                self.assertEqual(f.outbound, [])
                self.assertEqual(f.c.get(f.player + 0x3FA8), 1)
                f.click()
                self.assertEqual(len(f.outbound), 1)

    def test_changed_context_and_consumed_up_invalidate_press(self):
        for mutation in ('field', 'mode', 'identity', 'npc', 'consumed_up'):
            with self.subTest(mutation=mutation):
                f = self.fixture()
                f.outbound.clear()
                self.down(f)
                c = f.c
                if mutation == 'field':
                    c.put(0x58CCE4, c.get(0x58CCE4) + 4)
                elif mutation == 'mode':
                    c.put(0x5847D0, 1)
                elif mutation == 'identity':
                    c.put(f.player + 0x48, dialogue.PLAYER_ID + 1)
                elif mutation == 'npc':
                    c.put(f.player + 0x3CB0, dialogue.NPC_ID + 1)
                else:
                    # Original main prefilter consumes an UP outside field;
                    # a later stray field UP must not reuse the earlier DOWN.
                    self.up(f, 180, 500)
                self.up(f)
                self.assertEqual(f.outbound, [])

    def test_press_one_row_release_another_then_close_normally(self):
        f = self.fixture()
        c = f.c
        def point(i):
            row = c.get(0x583138 + 0x30 + i * 4)
            def signed(value):
                return value if value < 0x80000000 else value - 0x100000000
            return (200 + signed(c.get(row + 0x44)) + c.get(row + 0x4C) // 2,
                    200 + signed(c.get(row + 0x48)) + c.get(row + 0x50) // 2)
        accept, close = point(0), point(1)
        self.assertNotEqual(accept, close)
        f.outbound.clear()
        self.down(f, *accept)
        self.up(f, *close)
        self.assertEqual(f.outbound, [])
        f.click(*close)
        self.assertEqual(f.outbound, [struct.pack('<IB', 0x226, 0) + cstring('닫기')])


if __name__ == '__main__':
    unittest.main(verbosity=2)
