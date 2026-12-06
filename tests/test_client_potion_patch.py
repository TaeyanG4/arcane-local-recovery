"""Execute the dual-potion guard and original UI in isolated x86 memory."""
import hashlib
import struct
import unittest

from arcane import client_potion_patch as patch, client_shop_patch as buy
from arcane import client_sell_patch as sell
from arcane.arcane_protocol import frame
from arcane.shop_protocol import control, stock_snapshot, clear_stock
from arcane.world_protocol import event, batch
from test_client_sell_patch import SellHarness, build_sell_runtime, FOOD_ID
from shop_refresh_probe import NPC, BAG, stock_wire_rows
from shop_coin_probe import render_numbers
from shop_control_probe import original_session_assignment
from native_codec import OBJ, STACK
from unicorn import UC_HOOK_MEM_READ
from unicorn.x86_const import (UC_X86_REG_EBX, UC_X86_REG_ESI,
                               UC_X86_REG_EDI, UC_X86_REG_EBP, UC_X86_REG_ESP)

HEALTH_ID = 70_000_001
MAGIC_ID = 70_000_002


def build_potion_runtime():
    data = bytearray(build_sell_runtime())
    def change(offset, old, new, reason):
        if data[offset:offset + len(old)] != old or len(old) != len(new):
            raise AssertionError(reason)
        data[offset:offset + len(old)] = new
    patch.apply_potion_patch(data, change)
    return bytes(data)


class PotionHarness(SellHarness):
    def __init__(self, runtime, session_id=7):
        # Map the old image before it binds the session, then install the new
        # code/sites. The normal loader maps all PE sections before execution.
        super().__init__(build_sell_runtime(), session_id)
        self.c.uc.mem_map(patch.CODE_VA, patch.CODE_SIZE)
        self.c.uc.mem_write(patch.CODE_VA, runtime[patch.CODE_RAW:])
        self.c.extra_code_range = (buy.CODE_VA, patch.CODE_VA + patch.CODE_SIZE)
        for site, old, _ in patch.SITES:
            offset = site - patch.IMAGE_BASE
            self.c.uc.mem_write(site, runtime[offset:offset + len(old)])
            # The constructor already executed the old bind block. Invalidate
            # Unicorn's translated code after changing that callsite in memory.
            self.c.uc.ctl_remove_cache(site, site + len(old))
        self.potion_labels = patch.potion_code()[1]
        self.c.put(NPC + 0x22, 49, 2)
        self.c.put(self.ui + 0x11a8, self.ui + 0x3200)
        self.c.put(self.ui + 0x3200, 1)

    def open(self):
        self.c.call(self.potion_labels['do_buy'], self.ui, [NPC])

    def record(self, *, kind=1, epoch=1, revision=1, gold=750,
               health=3, magic=5, health_id=HEALTH_ID, magic_id=MAGIC_ID,
               session=None, owner=None, npc=None):
        # Independent wire fixture, not an invocation of the tested generator.
        return frame(b'#', struct.pack('<4sHBBIIQ8I', b'SHOP', 3, kind,
            int(kind == 1), self.session_id if session is None else session,
            self.player if owner is None else owner, revision, gold, epoch,
            self.c.get(NPC + 0x48) if npc is None else npc, health_id, 2,
            25 if kind == 1 else 0, health if kind == 1 else 0, magic_id,
            ) + struct.pack('<II', 35 if kind == 1 else 0, magic if kind == 1 else 0))

    def issue_potions(self, *, health=3, magic=5, gold=750, epoch=1,
                      revision=1, health_id=HEALTH_ID, magic_id=MAGIC_ID):
        self.wallet(gold, revision)
        self.open()
        self.feed(self.record(health=health, magic=magic, gold=gold,
            epoch=epoch, revision=revision, health_id=health_id, magic_id=magic_id))
        rows = []
        if health:
            rows.append((0, health_id, 191, health, 0))
        if magic:
            rows.append((1, magic_id, 193, magic, 0))
        body = stock_wire_rows(rows)
        self.feed(batch(self.player, [event(self.c.get(NPC + 0x48), 0x46, body[1:])]))

    def select_potion(self, slot, quantity=1):
        item = self.c.get(BAG + 4 * slot)
        self.c.put(self.ui + 0x1128, quantity)
        self.c.put(self.ui + 0x112c, slot)
        self.c.put(self.ui + 0x1130, self.c.get(item + 0x48) if item else 0)
        return item

    def confirm_potion(self):
        return self.c.call(0x42C7C0, self.ui, [0, 0, 0, 0x258])

    def direct_confirm(self, item, definition, quantity, npc=NPC):
        return self.c.call(self.potion_labels['confirm'], 0x58CC88,
                           [item, definition, quantity, npc])


class ClientPotionPatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = build_potion_runtime()

    def test_exact_old_fingerprint_and_new_pe_tamper_rejection(self):
        from arcane.client_arrival_patch import verify_arrival_patch, CODE_RAW as ARRIVAL_RAW
        self.assertEqual(hashlib.sha256(build_sell_runtime()).hexdigest(), patch.BASE_SHA256)
        patch.verify_potion_patch(self.runtime)
        verify_arrival_patch(self.runtime,require_fingerprint=True)
        verify_arrival_patch(build_sell_runtime(),require_fingerprint=True)
        self.assertEqual(hashlib.sha256(self.runtime).hexdigest(), patch.POTION_SHA256)
        self.assertEqual(len(self.runtime), patch.CODE_RAW + patch.CODE_SIZE)
        pe = struct.unpack_from('<I', self.runtime, 0x3c)[0]
        for offset in (patch.CODE_RAW, patch.CODE_RAW + patch.CORE_OFFSET,
                       patch.CODE_RAW + patch.CODE_SIZE - 1, patch.SECTION_HEADER,
                       patch.PRIVATE_SIZE_OFFSET, pe + 6, pe + 28, pe + 80,
                       sell.STATE_RAW, buy.CODE_RAW, ARRIVAL_RAW, 0xb25ed,
                       *(site - patch.IMAGE_BASE for site, _, _ in patch.SITES)):
            with self.subTest(offset=hex(offset)):
                bad = bytearray(self.runtime)
                bad[offset] ^= 1
                with self.assertRaises((ValueError, struct.error)):
                    patch.verify_potion_patch(bad)
                with self.assertRaises((ValueError, struct.error)):
                    verify_arrival_patch(bad,require_fingerprint=True)
        with self.assertRaises(ValueError):
            patch.apply_potion_patch(bytearray(self.runtime), lambda *args: None)

    def test_runtime_builder_and_rollback_preserve_exact_images(self):
        from prepare_runtime import SOURCE, build_client
        original = (SOURCE/'Main.exe').read_bytes()
        raw, manifest = build_client(original, positions=False)
        self.assertEqual(raw, self.runtime)
        self.assertTrue(manifest['potions'])
        off, manifest = build_client(original, potions=False)
        self.assertEqual(hashlib.sha256(off).hexdigest(), patch.BASE_SHA256)
        self.assertFalse(manifest['potions'])
        with self.assertRaises(ValueError): build_client(original, sell=False, potions=True)

    def test_original_prices_221_and_register_abi_for_both_products(self):
        for slot, definition, price, stock in ((0, 191, 25, HEALTH_ID),
                                               (1, 193, 35, MAGIC_ID)):
            with self.subTest(definition=definition):
                h = PotionHarness(self.runtime)
                h.issue_potions()
                self.assertEqual(h.phase(), 2)
                self.assertEqual(h.c.get(buy.STATE_VA + buy.DUAL_MODE), 3)
                h.select_potion(slot, 2)
                shown = render_numbers(h.c, h.ui, 0x42FDD4, 0x42FF3A)
                self.assertEqual([r[3] for r in shown if r[0] == '0x42a110'
                                  and r[1] in (0x104, 0x103)], [2 * price] * 2)
                self.assertEqual([r[3] for r in shown if r[0] == '0x42a110'
                                  and r[1] in (0x147, 0x146)], [750, 750])
                registers = (UC_X86_REG_EBX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP)
                before = [h.c.uc.reg_read(r) for r in registers]
                h.confirm_potion()
                self.assertEqual(h.requests[-1], struct.pack('<IB6I', 0x221, 0,
                    stock, 0, definition, 2, h.c.get(NPC + 0x48), 0))
                self.assertEqual(h.phase(), 3)
                self.assertEqual([h.c.uc.reg_read(r) for r in registers], before)
                self.assertEqual(h.c.uc.reg_read(UC_X86_REG_ESP), STACK + 0xf0000 + 20)
                h.feed(h.record())
                h.confirm_potion()
                h.select_potion(1 - slot)
                h.confirm_potion()
                self.assertEqual(len(h.requests), 2, 'one purchase consumes the entire quote')

    def test_empty_first_or_second_slot_still_buys_available_product(self):
        for health, magic, slot, definition in ((0, 5, 1, 193), (3, 0, 0, 191)):
            with self.subTest(definition=definition):
                h = PotionHarness(self.runtime)
                h.issue_potions(health=health, magic=magic)
                self.assertEqual(h.c.get(BAG + 4 * (1 - slot)), 0)
                h.select_potion(slot)
                h.confirm_potion()
                self.assertEqual(struct.unpack_from('<I', h.requests[-1], 13)[0], definition)
                self.assertEqual(h.phase(), 3)

    def test_insufficient_gold_and_exact_price_boundary(self):
        for slot, price in ((0, 25), (1, 35)):
            for gold in (price - 1, price, 2 * price - 1, 2 * price):
                with self.subTest(slot=slot, gold=gold):
                    h = PotionHarness(self.runtime)
                    h.issue_potions(gold=gold)
                    h.select_potion(slot, 2)
                    h.confirm_potion()
                    self.assertEqual(len(h.requests), 2 if gold >= 2 * price else 1)

    def test_quantity_definition_stock_slot_owner_color_and_ui_tamper(self):
        mutations = ('definition_arg', 'definition_item', 'stock', 'slot', 'owner',
                     'color', 'npc', 'active_npc', 'quantity_zero', 'quantity_over',
                     'quantity_negative', 'item_count', 'item_price', 'npc_price')
        for slot, definition in ((0, 191), (1, 193)):
            for mutation in mutations:
                with self.subTest(slot=slot, mutation=mutation):
                    h = PotionHarness(self.runtime)
                    h.issue_potions(health=2, magic=2)
                    item = h.select_potion(slot)
                    arg_definition, qty = definition, 1
                    if mutation == 'definition_arg': arg_definition = 193 if definition == 191 else 191
                    if mutation == 'definition_item': h.c.put(item + 0x22, 135, 2)
                    if mutation == 'stock': h.c.put(item + 0x48, 12345)
                    if mutation == 'slot':
                        h.c.put(BAG + 4 * slot, 0)
                        h.c.put(BAG + 4 * (1 - slot), item)
                    if mutation == 'owner': h.c.put(item + 0x98, OBJ + 0x4048)
                    if mutation == 'color': h.c.put(item + 0x9e, 1, 1)
                    if mutation == 'npc': h.c.put(NPC + 0x48, 12345)
                    if mutation == 'active_npc': h.c.put(h.ui + 0x12e4, 0)
                    if mutation == 'quantity_zero': qty = 0
                    if mutation == 'quantity_over': qty = 3
                    if mutation == 'quantity_negative': qty = 0xffffffff
                    if mutation == 'item_count': h.c.put(item + 0x9c, 0, 2)
                    if mutation == 'item_price': h.c.put(item + 0xd0, 1)
                    if mutation == 'npc_price': h.c.put(NPC + 0x454c, 5)
                    h.direct_confirm(item, arg_definition, qty)
                    self.assertEqual(len(h.requests), 1)
                    self.assertEqual(h.phase(), 2)

    def test_original_merchant_price_branch_matches_purchase_guard(self):
        for mode in range(7):
            for slot, price in ((0, 25), (1, 35)):
                with self.subTest(mode=mode, slot=slot):
                    h = PotionHarness(self.runtime)
                    h.issue_potions()
                    h.select_potion(slot, 2)
                    h.c.put(NPC + 0x454c, mode)
                    shown = render_numbers(h.c, h.ui, 0x42FDD4, 0x42FF3A)
                    amounts = [r[3] for r in shown if r[0] == '0x42a110'
                               and r[1] in (0x104, 0x103)]
                    if mode == 5:
                        self.assertNotEqual(amounts, [2 * price] * 2)
                    else:
                        self.assertEqual(amounts, [2 * price] * 2)
                    h.confirm_potion()
                    self.assertEqual(len(h.requests), 1 if mode == 5 else 2)
                    h.confirm_potion()
                    self.assertEqual(len(h.requests), 1 if mode == 5 else 2)

    def test_undyed_palette_keeps_original_buy_wire_and_rejects_dyes(self):
        for slot in (0, 1):
            for color in (0, 1, 127, 254, 255):
                with self.subTest(slot=slot, color=color):
                    h = PotionHarness(self.runtime)
                    h.issue_potions()
                    item = h.select_potion(slot, 2)
                    h.c.put(item + 0x9e, color, 1)
                    h.confirm_potion()
                    self.assertEqual(len(h.requests), 2 if color in (0, 255) else 1)
                    if color in (0, 255):
                        self.assertEqual(struct.unpack_from('<I', h.requests[-1], 25)[0],
                                         0xffffffff if color == 255 else 0)
                        h.confirm_potion()
                        self.assertEqual(len(h.requests), 2)

    def test_discounted_native_display_cannot_send_fixed_price_purchase(self):
        h = PotionHarness(self.runtime)
        h.issue_potions()
        h.select_potion(1, 2)
        effects = h.c.get(OBJ + 0x49d0)
        node = h.c.heap; h.c.heap += 32
        value = h.c.heap; h.c.heap += 32
        h.c.uc.mem_write(node, bytes(32)); h.c.uc.mem_write(value, bytes(32))
        h.c.put(node, h.c.get(effects + 0x10)); h.c.put(node + 8, value)
        h.c.put(value, 0x4c6); h.c.put(effects + 0x10, node)
        self.assertEqual(h.c.call(0x47CD20, effects, [0x4c6]), value)
        shown = render_numbers(h.c, h.ui, 0x42FDD4, 0x42FF3A)
        self.assertNotEqual([r[3] for r in shown if r[0] == '0x42a110'
                             and r[1] in (0x104, 0x103)], [70, 70])
        h.confirm_potion()
        self.assertEqual(len(h.requests), 1)

    def test_sender_failure_is_consumed_and_retry_cannot_send(self):
        for result in (0, 1, 0xffffffff):
            with self.subTest(result=result):
                h = PotionHarness(self.runtime)
                h.issue_potions()
                h.select_potion(1)
                calls = h.use_original_sender(result)
                h.confirm_potion(); h.confirm_potion()
                self.assertEqual(len(calls), 1)
                self.assertEqual(h.phase(), 3)

    def test_close_clears_two_rows_and_cursor_before_free(self):
        h = PotionHarness(self.runtime)
        h.issue_potions()
        stock = h.select_potion(1)
        health = h.c.get(BAG)
        h.c.put(h.ui + 0x11a8, h.ui + 0x3200)
        h.c.put(h.ui + 0x3200, 1)
        for offset in (0x12e8, 0x12f0, 0x1800): h.c.put(h.ui + offset, stock)
        h.feed(h.record(kind=2, revision=2, gold=715))
        self.assertEqual(h.phase(), 0)
        h.feed(clear_stock(h.player, h.c.get(NPC + 0x48)))
        self.assertEqual([h.c.get(BAG + off) for off in (0, 4)], [0, 0])
        self.assertEqual([h.c.get(h.ui + off) for off in (0x12e8, 0x12f0, 0x1800)], [0, 0, 0])
        reads = []
        for item in (health, stock):
            h.c.uc.hook_add(UC_HOOK_MEM_READ,
                lambda uc, access, address, size, value, unused: reads.append(address),
                begin=item, end=item + 0xe7)
        h.c.call(0x429F20, h.ui)
        self.assertEqual(reads, [])
        h.feed(h.record())
        self.assertEqual(h.phase(), 0)
        h.open()
        h.feed(h.record(epoch=2, revision=2, gold=715, health_id=HEALTH_ID + 10, magic_id=MAGIC_ID + 10))
        h.feed(h.record(kind=2, revision=2, gold=715))
        self.assertEqual(h.phase(), 2)
        self.assertEqual(h.c.get(buy.STATE_VA + buy.MAGIC_STOCK), MAGIC_ID + 10)

    def test_empty_quote_closes_pending_ui_and_never_reopens_from_tombstone(self):
        h = PotionHarness(self.runtime)
        h.wallet(); h.open()
        h.feed(h.record(kind=2))
        self.assertEqual(h.phase(), 0)
        self.assertEqual(h.c.get(h.ui + 0x3000), 0)
        h.feed(h.record())
        self.assertEqual(h.phase(), 0)

    def test_foreign_session_owner_and_old_revision_are_ignored(self):
        h = PotionHarness(self.runtime)
        h.wallet(revision=10); h.open()
        for args in (dict(session=6, revision=11), dict(owner=h.player + 1, revision=11),
                     dict(revision=9)):
            h.feed(h.record(**args))
        self.assertEqual((h.phase(), h.closed), (1, []))
        h.feed(h.record(revision=10))
        self.assertEqual(h.phase(), 2)

    def test_malformed_quote_and_conflicting_duplicates_close_transport(self):
        cases = ((4, '<H', 4), (7, '<B', 0), (28, '<I', 0x7fffffff),
                 (36, '<I', 0), (40, '<I', 1), (44, '<I', 24),
                 (48, '<I', 6), (52, '<I', HEALTH_ID), (52, '<I', 0),
                 (56, '<I', 25), (60, '<I', 6), (60, '<I', 0xffffffff))
        for offset, fmt, value in cases:
            with self.subTest(offset=offset, value=value):
                h = PotionHarness(self.runtime)
                h.wallet(); h.open()
                bad = bytearray(h.record()[5:])
                struct.pack_into(fmt, bad, offset, value)
                h.feed(frame(b'#', bytes(bad)), full_cleanup=True)
                self.assertEqual(h.closed, [0x1234])
                self.assertEqual(h.phase(), 0)
        for args in (dict(magic_id=MAGIC_ID + 1), dict(magic=4), dict(health=2),
                     dict(gold=749), dict(revision=2), dict(health=0, magic=0)):
            with self.subTest(args=args):
                h = PotionHarness(self.runtime); h.issue_potions()
                h.feed(h.record(**args))
                self.assertEqual(h.closed, [0x1234])

    def test_record_length_and_current_cross_version_close_fail_closed(self):
        for variant in ('short', 'long', 'v1_close', 'v1_open', 'v1_wallet'):
            with self.subTest(variant=variant):
                h = PotionHarness(self.runtime); h.issue_potions()
                if variant == 'short': wire = frame(b'#', h.record()[5:-1])
                if variant == 'long': wire = frame(b'#', h.record()[5:] + b'\0')
                if variant == 'v1_close': wire = control(7, h.player, 1, 750, kind=2,
                    epoch=1, npc=h.c.get(NPC + 0x48), stock=HEALTH_ID)
                if variant == 'v1_open': wire = control(7, h.player, 1, 750,
                    epoch=1, npc=h.c.get(NPC + 0x48), stock=HEALTH_ID, maximum=3)
                if variant == 'v1_wallet': wire = control(7, h.player, 2, 715)
                h.feed(wire)
                self.assertEqual(h.closed, [0x1234])

    def test_map_or_player_change_blocks_both_products(self):
        for address, value in ((0x58cce4, 0x150e000), (0x58ccc0, 0),
                               (0x533510, 12345), (OBJ + 0x48, 12345)):
            with self.subTest(address=hex(address)):
                h = PotionHarness(self.runtime); h.issue_potions()
                h.select_potion(1)
                h.c.put(address, value)
                h.confirm_potion()
                self.assertEqual(len(h.requests), 1)
                self.assertEqual(h.phase(), 0)

    def test_session_rebind_clears_extension_state(self):
        h = PotionHarness(self.runtime); h.issue_potions()
        # No live actor during a new assignment, as at a real reconnect.
        h.c.put(0x58ccc0, 0)
        self.assertEqual(original_session_assignment(h.c, 8), 8)
        self.assertEqual([h.c.get(buy.STATE_VA + off) for off in
            (buy.DUAL_MODE, buy.MAGIC_STOCK, buy.MAGIC_MAXIMUM)], [0, 0, 0])
        self.assertEqual(h.phase(), 0)

    def test_legacy_buy_then_dual_buy_then_legacy_sell_and_buy(self):
        h = PotionHarness(self.runtime)
        h.wallet(); h.open()
        npc = h.c.get(NPC + 0x48)
        h.feed(control(7, h.player, 1, 750, epoch=1, npc=npc, stock=HEALTH_ID, maximum=3))
        h.feed(stock_snapshot(h.player, npc, HEALTH_ID, 3))
        h.select_potion(0); h.confirm_potion()
        self.assertEqual(struct.unpack_from('<I', h.requests[-1])[0], 0x221)
        h.feed(control(7, h.player, 2, 725, kind=2, epoch=1, npc=npc, stock=HEALTH_ID))
        h.feed(clear_stock(h.player, npc))
        h.issue_potions(epoch=2, revision=2, gold=725)
        h.select_potion(1); h.confirm_potion()
        h.feed(h.record(kind=2, epoch=2, revision=3, gold=690))
        h.feed(clear_stock(h.player, npc))
        h.c.put(NPC + 0x22, 71, 2)
        h.open_sale(); h.feed(h.sale_control(1, epoch=3, revision=3, gold=690))
        h.select(); h.confirm()
        self.assertEqual(h.requests[-1], struct.pack('<IB5I', 0x222, 1, FOOD_ID, 3, 135, 1, npc))
        h.feed(h.sale_control(2, epoch=3, revision=4, gold=698))
        h.feed(h.sale_control(3, epoch=3, revision=4, gold=698))
        self.assertEqual(h.phase(), 0)
        h.open()
        self.assertEqual(h.c.get(buy.STATE_VA + buy.DUAL_MODE), 0)
        h.feed(control(7, h.player, 4, 698, epoch=4, npc=npc, stock=HEALTH_ID + 20, maximum=1))
        h.feed(stock_snapshot(h.player, npc, HEALTH_ID + 20, 1))
        h.select_potion(0); h.confirm_potion()
        self.assertEqual(h.phase(), 3)


if __name__ == '__main__':
    unittest.main()
