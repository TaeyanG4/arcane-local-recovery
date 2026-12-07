"""Version 1.0.0: original equipment sale prices and bag selection, no GUI."""
import hashlib
import functools
import re
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'inspection/shop-protocol-research'))

from arcane.world_protocol import event, UNASSIGNED_ID
from test_native_inventory import NativeInventoryTests
from native_codec import OBJ
from shop_refresh_probe import prepare, NPC, OWNER
from shop_coin_probe import sender_boundary, render_numbers
from resource_catalog import read_archive, tokenize
from arcane import client_equipment_sale_patch as patch, client_vitals_patch as vitals
from arcane import client_loot_shop_patch as loot, client_potion_patch as potion
from arcane import client_sell_patch as sell, client_shop_patch as buy
from arcane.arcane_protocol import frame
from arcane.world_protocol import batch
from arcane.client_image import verify_windows_image_bytes
from test_client_potion_patch import PotionHarness, build_potion_runtime
from test_client_vitals import build_vitals_runtime
from unicorn import UC_HOOK_MEM_READ

def stock_prices():
    source = (ROOT/'arcane/rust/src/equipment.rs').read_text(encoding='utf-8')
    return {int(d): int(p) for d, p in re.findall(
        r'(?:Weapon|Armor) \{\s*(?:knowledge: \d+,\s*)?definition: (\d+),.*?price: (\d+),',
        source, re.S) if int(p)}


def original_prices():
    raw = (ROOT/'runtime/Arcane.res').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == '43a00de1d7f072c5df8fa28e4f0f2ebf7e021987bb4b0a94a0c7f94e987399a6'
    files = read_archive(raw)
    symbols = {r[1]['value']: r[2]['value'] for r in tokenize(files['definearcane.h']['raw'])
               if len(r) == 3 and r[0]['value'] == '#define'}
    return {int(symbols[r[0]['value']]): int(r[23]['value'])
            for r in tokenize(files['property.inc']['raw'])
            if len(r) == 79 and r[0]['value'] in symbols and symbols[r[0]['value']].isdigit()
            and r[23]['value'].isdigit()}


class OriginalEquipmentSaleTests(unittest.TestCase):
    def test_original_yahya_bag_prices_and_writer_for_all_stock(self):
        stock, raw = stock_prices(), original_prices()
        self.assertEqual(len(stock), 69)
        for definition, buy_price in stock.items():
            with self.subTest(definition=definition):
                c, ui, bag, potion, _ = prepare(False)
                player = c.get(OBJ+0x48)
                item_id = 100_000_200
                item = dict(wire_id=item_id, definition_id=definition, quantity=1,
                            container=0, slot=1, color=255)
                # Original event21 fixture; the preserved Python v21 grant
                # helper deliberately supports fewer definitions than Rust.
                grant = event(player, 0x21, struct.pack('<6I', UNASSIGNED_ID,
                    item_id, definition, 1, player, 255))
                NativeInventoryTests().dispatch(c, player, [grant])
                pointer = c.get(bag+4)
                self.assertEqual(c.get(pointer+0x48), item_id)
                # The NPC identity is fixture setup; all price/selection/writer
                # instructions below execute from the preserved original image.
                c.put(NPC+0x20, 115, 2)
                c.put(ui+0x119c, ui+0x3000); c.put(ui+0x3000, 0)
                boundary = sender_boundary(c)
                c.call(0x428660, ui, [NPC, 0])
                self.assertEqual(boundary['sent'], [struct.pack('<II', 0x32c, OWNER)])
                c.call(0x42d400, ui, [0x76+33, 0x1cf, 0, 0x388])
                self.assertEqual((c.get(ui+0x1128), c.get(ui+0x112c)), (1, 1))
                shown = render_numbers(c, ui, 0x42ff3a, 0x43008d)
                prices = [r[3] for r in shown if r[0]=='0x42a110' and r[1] in (0x109, 0x108)]
                # 42ffae calls GetPrice; the preserved sale renderer applies
                # double 0.4 at 50f2b8, divides by ten, then caps at 1000.
                self.assertEqual(c.call(0x4703e0, pointer), raw[definition])
                self.assertEqual(prices, [min(raw[definition]//25, 1000)]*2)
                self.assertLessEqual(prices[0], buy_price)
                c.call(0x42d400, ui, [0, 0, 0, 0x384])
                self.assertEqual(boundary['sent'][-1], struct.pack('<IB5I',
                    0x222, 0, item_id, 0, definition, 1, OWNER))
                self.assertEqual(c.get(bag+4), pointer)
                self.assertEqual(c.get(bag+41*4), potion)


@functools.lru_cache(maxsize=1)
def build_equipment_runtime():
    data = bytearray(build_vitals_runtime())
    def replace(offset, old, new, reason):
        if data[offset:offset+len(old)] != old or len(old) != len(new):
            raise AssertionError(reason)
        data[offset:offset+len(old)] = new
    patch.apply_equipment_sale_patch(data, replace)
    return bytes(data)


class EquipmentHarness(PotionHarness):
    def __init__(self, definition=59, item_id=100_000_200, session_id=7):
        super().__init__(build_potion_runtime(), session_id)
        runtime = build_equipment_runtime()
        start = potion.CODE_VA+potion.CODE_SIZE
        self.c.uc.mem_map(start, patch.CODE_VA+patch.CODE_SIZE-start)
        self.c.uc.mem_write(start, runtime[potion.CODE_RAW+potion.CODE_SIZE:])
        self.c.extra_code_range = (buy.CODE_VA, patch.CODE_VA+patch.CODE_SIZE)
        for module in (loot, vitals, patch):
            for site, old, _ in module.sites():
                self.c.uc.mem_write(site, runtime[site-patch.IMAGE_BASE:site-patch.IMAGE_BASE+len(old)])
                self.c.uc.ctl_remove_cache(site, site+len(old))
        self.labels = patch.equipment_sale_code()[1]
        self.read_npc_identity(115)
        self.definition, self.item_id = definition, item_id
        NativeInventoryTests().dispatch(self.c, self.player, [event(self.player, 0x21,
            struct.pack('<6I', UNASSIGNED_ID, item_id, definition, 1, self.player, 255))])
        self.item = self.c.get(self.player_bag+8)
        assert self.c.get(self.item+0x48) == item_id
        self.requests.clear()

    def open_sale(self): self.c.call(self.labels['do_sell'], self.ui, [NPC, 0])
    def select(self): self.c.call(0x42d400, self.ui, [0x76+33*2, 0x1cf, 0, 0x388])
    def read_saved_player(self, wire):
        super().read_saved_player(wire)
        self.item = self.c.get(self.player_bag+8)
    def sale_control(self, kind, epoch=1, revision=1, gold=750, version=5, session=None):
        return frame(b'#', struct.pack('<4sHBBIIQ7I', b'SHOP', version, kind, 3 if kind==1 else 2,
            self.session_id if session is None else session, self.player, revision, gold, epoch,
            self.c.get(NPC+0x48), 0, version, 0 if version!=2 or kind!=1 else 8, int(kind==1)))

    def cleanup(self, *, cancelled, epoch=1, revision=1, gold=750):
        self.feed(self.sale_control(2, epoch, revision, gold))
        events = [event(self.player, 0x39, struct.pack('<II', self.item_id, 1))] if cancelled else []
        events += [event(self.player, 0x20, struct.pack('<5I', UNASSIGNED_ID,
            UNASSIGNED_ID, definition, 1, self.player)) for definition in sell.EQUIPMENT_DEFINITIONS]
        if not cancelled:
            events.append(event(self.player, 0x22, struct.pack('<I', self.item_id)))
        self.feed(batch(self.player, events))
        self.feed(self.sale_control(3, epoch, revision, gold))


class EquipmentSaleClientTests(unittest.TestCase):
    def test_exact_image_loader_all_legacy_bytes_and_tamper_rejection(self):
        raw = build_equipment_runtime()
        patch.verify_equipment_sale_patch(raw); verify_windows_image_bytes(raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), patch.EQUIPMENT_SALE_SHA256)
        self.assertEqual(set(stock_prices()), set(sell.EQUIPMENT_DEFINITIONS))
        for offset in (patch.CODE_RAW, len(raw)-1, patch.SECTION_HEADER,
                       vitals.SECTION_HEADER+48, 0x42d560-patch.IMAGE_BASE, buy.CODE_RAW):
            changed = bytearray(raw); changed[offset] ^= 1
            with self.assertRaises(ValueError): patch.verify_equipment_sale_patch(changed)

    def test_all_stock_original_selection_capped_price_and_single_guarded_writer(self):
        original = original_prices()
        for definition in stock_prices():
            with self.subTest(definition=definition):
                h = EquipmentHarness(definition); h.issue(); h.select()
                self.assertEqual(h.phase(), sell.ISSUED)
                shown = render_numbers(h.c, h.ui, 0x42ff3a, 0x43008d)
                self.assertEqual([r[3] for r in shown if r[0]=='0x42a110' and r[1] in (0x109,0x108)],
                                 [min(original[definition]//25, 1000)]*2)
                h.requests.clear(); h.confirm(); h.confirm()
                h.c.call(0x449be0, 0x58cc88, [h.item, definition, 1, NPC])
                self.assertEqual(h.requests, [struct.pack('<IB5I', 0x222, 1,
                    h.item_id, 1, definition, 1, h.c.get(NPC+0x48))])

    def test_cancel_pending_selected_and_commit_clear_cursors_without_freed_reads(self):
        for pending, cancelled in ((True, True), (False, True), (False, False)):
            with self.subTest(pending=pending, cancelled=cancelled):
                h = EquipmentHarness(91); h.wallet(); h.open_sale()
                if not pending:
                    h.feed(h.sale_control(1)); h.select()
                h.requests.clear()
                if cancelled: h.c.call(0x4287f0, h.ui)
                else: h.confirm()
                if pending: h.feed(h.sale_control(1))
                self.assertEqual(len(h.requests), 1)
                self.assertEqual(h.requests[0][4], 2 if cancelled else 1)
                for off in (0x12e8,0x12f0,0x1800): h.c.put(h.ui+off,h.item)
                h.cleanup(cancelled=cancelled)
                self.assertEqual(h.phase(),0)
                self.assertEqual(h.c.get(h.player_bag+8), h.item if cancelled else 0)
                self.assertEqual([h.c.get(h.ui+off) for off in (0x12e8,0x12f0,0x1800)], [0,0,0])
                reads=[]
                h.c.uc.hook_add(UC_HOOK_MEM_READ,lambda u,a,p,s,v,d:reads.append(p),begin=h.item,end=h.item+0xe7)
                h.c.call(0x429f20,h.ui); self.assertEqual(reads,[])
                if cancelled:
                    h.open_sale(); h.feed(h.sale_control(1,2)); h.select(); h.confirm()
                    self.assertEqual(struct.unpack('<IB5I',h.requests[-1])[3],2)

    def test_wrong_item_color_count_owner_and_native_npc_identity_rejected(self):
        for mutation in ('food','color0','dye','quantity','held','owner','motion'):
            with self.subTest(mutation=mutation):
                h=EquipmentHarness(); h.issue(); h.select(); h.requests.clear()
                if mutation=='food': h.c.call(0x42d400,h.ui,[0x76+33,0x1cf,0,0x388])
                elif mutation=='color0': h.c.put(h.item+0x9e,0,1)
                elif mutation=='dye': h.c.put(h.item+0x9e,1,1)
                elif mutation=='quantity': h.c.put(h.ui+0x1128,2)
                elif mutation=='held': h.c.put(h.item+0x46,h.c.uc.mem_read(h.item+0x46,1)[0]|4,1)
                elif mutation=='owner': h.c.put(h.item+0x98,OBJ+0x4218)
                elif mutation=='motion':
                    h=EquipmentHarness();h.read_npc_identity(49);h.c.put(NPC+0x22,115,2)
                    h.wallet();h.open_sale();self.assertEqual(h.requests,[]);continue
                h.confirm();self.assertEqual(h.requests,[])

    def test_other_sale_versions_cannot_rearm_equipment_quote(self):
        for version in (2,4):
            with self.subTest(version=version):
                h=EquipmentHarness();h.issue()
                h.feed(h.sale_control(2,session=99,version=version))
                self.assertEqual(h.phase(),sell.ISSUED)
                h.feed(h.sale_control(2,version=version))
                self.assertEqual(len(h.closed),1);self.assertEqual(h.phase(),0)
