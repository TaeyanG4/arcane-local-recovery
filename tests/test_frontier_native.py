"""Version 1.0.0: native trophy prices, selection and exact candidate image."""
import hashlib
import struct
import unittest
from arcane import client_frontier_patch as patch, client_loot_shop_patch as loot
from arcane import client_equipment_sale_patch as previous
from arcane.client_image import verify_windows_image_bytes
from arcane.world_protocol import event, batch, UNASSIGNED_ID
from test_equipment_sale import EquipmentHarness, build_equipment_runtime
import test_client_loot_shop as native
from shop_coin_probe import render_numbers
from shop_refresh_probe import NPC
from prepare_runtime import SOURCE, build_client


class FrontierHarness(EquipmentHarness):
    def __init__(self,definition=2035,*,frontier=True):
        super().__init__(definition)
        if frontier:
            self.c.uc.mem_write(loot.CODE_VA,patch.section(True))
            self.c.uc.ctl_remove_cache(loot.CODE_VA,loot.CODE_VA+loot.CODE_SIZE)
        self.read_npc_identity(61)
        self.loot,self.loot_id=self.item,self.item_id
        self.requests.clear()

    sale_control=native.LootHarness.sale_control

    def read_saved_player(self,wire):
        super().read_saved_player(wire)
        self.loot=self.item

    def clear_cursor(self):
        self.feed(batch(self.player,[event(self.player,0x20,struct.pack('<5I',
            UNASSIGNED_ID,UNASSIGNED_ID,d,1,self.player)) for d in (2031,2033,2035,2054,2061)]))


class FrontierClientTests(unittest.TestCase):
    def harness(self):return FrontierHarness()
    test_owned_single_item_guards=native.RegionalLootShopTests.test_leather_requires_current_owned_unmodified_single_item

    def test_exact_image_loader_tampering_and_legacy_rejection(self):
        old=build_equipment_runtime()
        raw,manifest=build_client((SOURCE/'Main.exe').read_bytes(),equipment_sale=True,frontier=True)
        self.assertTrue(manifest['frontier'])
        self.assertEqual(hashlib.sha256(old).hexdigest(),previous.EQUIPMENT_SALE_SHA256)
        patch.verify_frontier_patch(raw);verify_windows_image_bytes(raw)
        self.assertEqual(len(raw),len(old))
        with self.assertRaises(ValueError):patch.verify_frontier_patch(old)
        with self.assertRaises(ValueError):previous.verify_equipment_sale_patch(raw)
        with self.assertRaises(ValueError):build_client((SOURCE/'Main.exe').read_bytes(),frontier=True)
        for offset in (loot.CODE_RAW,loot.CODE_RAW+loot.CODE_SIZE-1,loot.SECTION_HEADER,len(raw)-1,0x42d560-0x400000):
            changed=bytearray(raw);changed[offset]^=1
            with self.assertRaises(ValueError):patch.verify_frontier_patch(changed)
        for definition in (2035,2061):
            h=FrontierHarness(definition,frontier=False);h.issue();h.select();h.requests.clear();h.confirm()
            self.assertEqual(h.requests,[])

    def test_both_trophies_native_price_writer_cancel_and_cleanup(self):
        for definition,price in ((2035,18),(2061,15)):
            with self.subTest(definition=definition):
                h=FrontierHarness(definition);h.issue();h.select()
                shown=render_numbers(h.c,h.ui,0x42ff3a,0x43008d)
                self.assertEqual([r[3] for r in shown if r[0]=='0x42a110' and r[1] in (0x109,0x108)],[price]*2)
                h.c.call(0x4287f0,h.ui)
                h.feed(h.sale_control(2));h.feed(batch(h.player,[event(h.player,0x39,struct.pack('<II',h.loot_id,1))]))
                h.clear_cursor();h.feed(h.sale_control(3))
                self.assertEqual(h.c.get(h.player_bag+8),h.loot)
                h.open_sale();h.feed(h.sale_control(1,epoch=2));h.select();h.requests.clear();h.confirm();h.confirm()
                self.assertEqual(h.requests,[struct.pack('<IB5I',0x222,1,h.loot_id,2,definition,1,h.c.get(NPC+0x48))])
                h.feed(h.sale_control(2,epoch=2,revision=2,gold=750+price));h.clear_cursor()
                h.feed(batch(h.player,[event(h.player,0x22,struct.pack('<I',h.loot_id))]))
                h.feed(h.sale_control(3,epoch=2,revision=2,gold=750+price))
                self.assertEqual(h.phase(),0);self.assertEqual(h.c.get(h.player_bag+8),0)
                for offset in (0x12e8,0x12f0,0x1800):self.assertEqual(h.c.get(h.ui+offset),0)


if __name__=='__main__':unittest.main()
