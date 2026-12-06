"""Native scrollbar X hit testing and trade cancellation, without a window.

The actual 426ee0 hit test and 42e880 button dispatcher run. OS pointer
delivery is outside this fixture; no internal close routine is invoked.
"""
import struct
import unittest

from arcane import client_vitals_patch as vitals, client_shop_patch as shop
from test_client_sell_patch import SellHarness, build_sell_runtime
from test_client_shop_patch import ShopHarness, build_runtime
from test_client_vitals import build_vitals_runtime
from test_native_menu import body_request


def install_close_bridge(h):
    runtime = build_vitals_runtime()
    h.c.uc.mem_map(vitals.CODE_VA, 2 * vitals.SECTION_SIZE)
    h.c.uc.mem_write(vitals.CODE_VA, runtime[vitals.CODE_RAW:])
    h.c.extra_code_range = (shop.CODE_VA, vitals.STATE_VA)
    site = 0x42e880
    h.c.uc.mem_write(site, runtime[site-0x400000:site-0x400000+5])
    h.c.uc.ctl_remove_cache(site, site+5)
    return h


class TradeCloseButtonTests(unittest.TestCase):
    def fixture(self, kind, *, pending=False, patched=True):
        h = (SellHarness(build_sell_runtime()) if kind == 18 else
             ShopHarness(build_runtime(), allow_stack_send=True))
        if patched:
            install_close_bridge(h)
        h.wallet()
        if kind == 18:
            h.open_sale()
            if not pending:
                h.feed(h.sale_control(1))
        else:
            h.open()
            if not pending:
                from arcane.shop_protocol import control
                from shop_refresh_probe import NPC, STOCK_ID
                h.feed(control(h.session_id,h.player,1,750,kind=1,epoch=1,
                               npc=h.c.get(NPC+0x48),stock=STOCK_ID,maximum=5))
        h.requests.clear()
        return h

    def click(self, h, kind, button=2):
        panel = h.c.get(h.ui+0x11d4+kind*4)
        self.assertNotEqual(panel, 0)
        x = (h.c.get(panel+8)+h.c.get(panel+16))//2
        y = h.c.get(panel+12)-27 if button == 2 else (
            h.c.get(panel+12)-8 if button == 1 else h.c.get(panel+20)+8)
        hit = h.c.call(0x426ee0, panel, [x,y])
        self.assertEqual(hit,button)
        h.c.call(0x42e880,h.ui,[kind,hit])

    def test_native_x_sends_authoritative_close_for_buy_and_sell(self):
        for kind in (14,18):
            for pending in (False,True):
                with self.subTest(kind=kind,pending=pending):
                    h=self.fixture(kind,pending=pending)
                    phase=h.c.get(shop.STATE_VA+shop.PHASE)
                    self.click(h,kind)
                    self.assertEqual(h.requests,[body_request('닫기')])
                    # Retain selection until the server restores/clears it.
                    self.assertEqual(h.c.get(shop.STATE_VA+shop.PHASE),phase)

    def test_original_x_has_no_purchase_or_sale_handler(self):
        for kind in (14,18):
            h=self.fixture(kind,patched=False)
            self.click(h,kind)
            self.assertEqual(h.requests,[])

    def test_scroll_arrows_do_not_cancel_and_sent_trade_cannot_be_cancelled(self):
        for kind,sent in ((14,3),(18,12)):
            h=self.fixture(kind)
            for button in (0,1):
                self.click(h,kind,button)
            self.assertEqual(h.requests,[])
            h.c.put(shop.STATE_VA+shop.PHASE,sent)
            self.click(h,kind)
            self.assertEqual(h.requests,[])


if __name__ == '__main__':
    unittest.main()
