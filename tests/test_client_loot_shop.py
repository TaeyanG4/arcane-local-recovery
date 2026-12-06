"""Candidate dungeon sale with original x86 UI; disposable memory, no GUI."""
import functools
import hashlib
import struct
import unittest

from arcane import client_loot_shop_patch as patch
from arcane import client_sell_patch as sell, client_shop_patch as buy
from arcane import client_potion_patch as potion
from arcane.arcane_protocol import frame
from arcane.world_protocol import event,batch,UNASSIGNED_ID
from arcane.client_image import verify_windows_image_bytes
import test_client_potion_patch as potions
import test_client_arrow as arrows
import test_dungeon_campaign as campaign
import test_native_inventory as inventory
from shop_coin_probe import render_numbers
from shop_refresh_probe import NPC
from shop_control_probe import original_session_assignment
from native_codec import OBJ,STACK
from unicorn import UC_HOOK_CODE,UC_HOOK_MEM_READ
from unicorn.x86_const import UC_X86_REG_EBX,UC_X86_REG_ESI,UC_X86_REG_EDI,UC_X86_REG_ESP


@functools.lru_cache(maxsize=2)
def build_loot_runtime(regional=False):
    data=bytearray(arrows.build_arrow_runtime())
    def change(offset,old,new,reason):
        if data[offset:offset+len(old)]!=old or len(old)!=len(new):raise AssertionError(reason)
        data[offset:offset+len(old)]=new
    patch.apply_loot_shop_patch(data,change,regional=regional)
    return bytes(data)


class LootHarness(potions.PotionHarness):
    def __init__(self,definition=2031,session_id=7,*,regional=False):
        super().__init__(potions.build_potion_runtime(),session_id)
        runtime=build_loot_runtime(regional)
        start=potion.CODE_VA+potion.CODE_SIZE
        self.c.uc.mem_map(start,patch.CODE_VA+patch.CODE_SIZE-start)
        self.c.uc.mem_write(start,runtime[potion.CODE_RAW+potion.CODE_SIZE:])
        self.c.extra_code_range=(buy.CODE_VA,patch.CODE_VA+patch.CODE_SIZE)
        for site,old,_ in patch.sites():
            self.c.uc.mem_write(site,runtime[site-patch.IMAGE_BASE:site-patch.IMAGE_BASE+len(old)])
            self.c.uc.ctl_remove_cache(site,site+len(old))
        self.loot_labels=patch.loot_code(regional=regional)[1]
        self.regional=regional
        self.read_npc_identity(61)
        self.definition=definition;self.loot_id=100000200
        wire=campaign.CampaignNativeTests().rust(op='live_item_add',player=self.player,
            item=dict(wire_id=self.loot_id,definition_id=definition,quantity=1,container=0,slot=2,color=0))
        inventory.NativeInventoryTests().dispatch(self.c,self.player,[wire])
        self.loot=self.c.get(self.player_bag+8)
        assert self.c.get(self.loot+0x48)==self.loot_id
        self.requests.clear()

    def sale_control(self,kind,epoch=1,revision=1,gold=750,session=None):
        return frame(b'#',struct.pack('<4sHBBIIQ7I',b'SHOP',4,kind,3 if kind==1 else 2,
            self.session_id if session is None else session,self.player,revision,gold,epoch,
            self.c.get(NPC+0x48),0,4,0,1 if kind==1 else 0))

    def open_sale(self):self.c.call(self.loot_labels['do_sell'],self.ui,[NPC,0])
    def select(self):self.c.call(0x42d400,self.ui,[0x76+33*2,0x1cf,0,0x388])
    def clear_cursor(self):
        self.feed(batch(self.player,[event(self.player,0x20,struct.pack('<5I',
            UNASSIGNED_ID,UNASSIGNED_ID,d,1,self.player)) for d in ((2031,2033,2054) if self.regional else (2031,2054))]))


class RegionalLootShopTests(unittest.TestCase):
    def harness(self):return LootHarness(2033,regional=True)

    def test_rust_npc_reader_opens_james_and_olga_sales(self):
        from test_native_protocol import NativeProtocolTests
        for creature,mode in ((61,4),(71,0)):
            with self.subTest(creature=creature):
                h=self.harness()
                actor=dict(NativeProtocolTests().character(),npc=True,creature=creature,
                           object_id=h.c.get(NPC+0x48))
                wire=campaign.CampaignNativeTests().rust(op='player',character=actor,preview=False)
                h.read_npc_identity(creature,wire)
                self.assertEqual(struct.unpack('<HH',h.c.uc.mem_read(NPC+0x20,4)),(creature,30))
                h.wallet();h.open_sale()
                self.assertEqual(h.requests,[struct.pack('<II',0x32c,h.c.get(NPC+0x48))])
                self.assertEqual(h.c.get(sell.STATE_VA+sell.LOOT_MODE),mode)
        h=self.harness();h.read_npc_identity(49);h.c.put(NPC+0x22,61,2)
        h.wallet();h.open_sale()
        self.assertEqual(h.requests,[])

    def test_original_saved_loot_palette_can_sell_once_but_dyes_are_rejected(self):
        from test_native_protocol import NativeProtocolTests
        for definition in (2031,2033,2054):
            character=NativeProtocolTests().character()
            character['items']=[dict(wire_id=100000200,definition_id=definition,quantity=1,container=0,slot=2,color=0)]
            wire=campaign.CampaignNativeTests().rust(op='player',character=character,preview=False)
            for color in (None,0,1,254):
                with self.subTest(definition=definition,color=color):
                    h=LootHarness(definition,regional=True);h.read_saved_player(wire)
                    self.assertEqual(bytes(h.c.uc.mem_read(h.loot+0x9e,1)),b'\xff')
                    if color is not None:h.c.put(h.loot+0x9e,color,1)
                    h.issue();h.select();h.requests.clear();h.confirm();h.confirm()
                    if color in (None,0):
                        self.assertEqual(h.requests,[struct.pack('<IB5I',0x222,1,h.loot_id,1,definition,1,h.c.get(NPC+0x48))])
                    else:self.assertEqual(h.requests,[])

    def test_original_leather_price_confirm_and_single_use(self):
        h=self.harness();h.issue();h.select()
        shown=render_numbers(h.c,h.ui,0x42ff3a,0x43008d)
        self.assertEqual([r[3] for r in shown if r[0]=='0x42a110' and r[1] in (0x109,0x108)],[13,13])
        h.confirm()
        self.assertEqual(struct.unpack('<IB5I',h.requests[-1]),(0x222,1,h.loot_id,1,2033,1,h.c.get(NPC+0x48)))
        n=len(h.requests);h.confirm();h.c.call(0x449be0,0x58cc88,[h.loot,2033,1,NPC])
        self.assertEqual(len(h.requests),n)

    def test_leather_cancel_reselect_and_success_cleanup(self):
        h=self.harness();h.issue();h.select();h.c.call(0x4287f0,h.ui)
        h.feed(h.sale_control(2));h.feed(batch(h.player,[event(h.player,0x39,struct.pack('<II',h.loot_id,1))]))
        h.clear_cursor();h.feed(h.sale_control(3))
        for offset in (0x12e8,0x12f0,0x1800):self.assertEqual(h.c.get(h.ui+offset),0)
        self.assertEqual(h.c.get(h.player_bag+8),h.loot)
        h.open_sale();h.feed(h.sale_control(1,epoch=2));h.select();h.confirm()
        self.assertEqual(struct.unpack('<IB5I',h.requests[-1])[2:5],(h.loot_id,2,2033))
        for offset in (0x12e8,0x12f0,0x1800):h.c.put(h.ui+offset,h.loot)
        h.feed(h.sale_control(2,epoch=2,revision=2,gold=763));h.clear_cursor()
        h.feed(batch(h.player,[event(h.player,0x22,struct.pack('<I',h.loot_id))]))
        self.assertEqual(h.c.get(h.player_bag+8),0)
        self.assertEqual(h.c.get(h.player_bag+4),h.food)
        reads=[]
        h.c.uc.hook_add(UC_HOOK_MEM_READ,lambda u,a,p,s,v,d:reads.append(p),begin=h.loot,end=h.loot+0xe7)
        h.c.call(0x429f20,h.ui);self.assertEqual(reads,[])
        h.feed(h.sale_control(3,epoch=2,revision=2,gold=763));self.assertEqual(h.phase(),0)

    def test_legacy_image_stays_exact_and_rejects_leather(self):
        old=build_loot_runtime();new=build_loot_runtime(True)
        self.assertEqual(hashlib.sha256(old).hexdigest(),patch.LOOT_SHA256)
        self.assertEqual(hashlib.sha256(new).hexdigest(),patch.REGIONAL_SHA256)
        from prepare_runtime import SOURCE,build_client
        prepared,manifest=build_client((SOURCE/'Main.exe').read_bytes(),vitals=False)
        self.assertEqual(prepared,new);self.assertTrue(manifest['regional'])
        with self.assertRaises(ValueError):build_client((SOURCE/'Main.exe').read_bytes(),loot_shop=False,regional=True)
        self.assertNotEqual(old,new)
        patch.verify_loot_shop_patch(new,regional=True);verify_windows_image_bytes(new)
        with self.assertRaises(ValueError):patch.verify_loot_shop_patch(new)
        with self.assertRaises(ValueError):patch.verify_loot_shop_patch(old,regional=True)
        for offset in (patch.CODE_RAW,patch.CODE_RAW+patch.CODE_SIZE-1,patch.SECTION_HEADER,
                       sell.SECTION_HEADER+48,0x42d560-patch.IMAGE_BASE,buy.CODE_RAW):
            changed=bytearray(new);changed[offset]^=1
            with self.assertRaises(ValueError):patch.verify_loot_shop_patch(changed,regional=True)
        h=LootHarness(2033);h.issue();h.select();h.requests.clear();h.confirm()
        self.assertEqual(h.requests,[])

    def test_leather_requires_current_owned_unmodified_single_item(self):
        for mutation in ('quantity','color','held','wrong_definition','wrong_owner','foreign_session','stale_epoch'):
            with self.subTest(mutation=mutation):
                h=self.harness();h.issue(epoch=2);h.select();h.requests.clear()
                if mutation=='quantity':h.c.put(h.ui+0x1128,2)
                elif mutation=='color':h.c.put(h.loot+0x9e,1,1)
                elif mutation=='held':h.c.put(h.loot+0x46,4,1)
                elif mutation=='wrong_definition':h.c.put(h.loot+0x22,2034,2)
                elif mutation=='wrong_owner':h.c.put(h.loot+0x98,0)
                elif mutation=='foreign_session':
                    h.feed(h.sale_control(1,epoch=3,session=99));h.confirm()
                    self.assertEqual(struct.unpack('<IB5I',h.requests[-1])[3],2);continue
                elif mutation=='stale_epoch':
                    h.confirm();n=len(h.requests);h.feed(h.sale_control(3,epoch=1));h.confirm()
                    self.assertEqual(len(h.requests),n);continue
                h.confirm();self.assertEqual(h.requests,[])


class LootShopTests(unittest.TestCase):
    def test_pending_abort_and_original_transport_failure_are_single_use(self):
        h=LootHarness();h.wallet();h.open_sale();h.c.call(0x4287f0,h.ui)
        self.assertEqual(h.phase(),sell.ABORTED)
        h.feed(h.sale_control(1));self.assertEqual(struct.unpack('<IB5I',h.requests[-1])[1],2)
        for result in (0,-1):
            h=LootHarness();h.issue();h.select();calls=h.use_original_sender(result)
            h.confirm();h.confirm();self.assertEqual(len(calls),1)
            self.assertEqual(h.phase(),0 if result<0 else sell.SENT)
            if result<0:self.assertEqual(h.closed,[0x1234])

    def test_malformed_record_and_quote_identity_fail_closed(self):
        # Offsets are relative to the 52-byte SHOP record, after framing.
        for offset,value,size in ((7,2,1),(28,0,4),(32,0,4),(36,1,4),(40,2,4),(44,7,4),(48,2,4)):
            h=LootHarness();h.wallet();h.open_sale();raw=bytearray(h.sale_control(1))
            raw[5+offset:5+offset+size]=value.to_bytes(size,'little');h.feed(raw)
            self.assertEqual(h.closed,[0x1234],(offset,value))
        for delta in (-1,1):
            h=LootHarness();h.wallet();h.open_sale();body=h.sale_control(1)[5:]
            h.feed(frame(b'#',body[:-1] if delta<0 else body+b'\0'));self.assertEqual(h.closed,[0x1234])

    def test_old_close_and_duplicate_open_cannot_rearm_consumed_sale(self):
        h=LootHarness();h.issue(epoch=2);h.select();h.confirm();count=len(h.requests)
        h.feed(h.sale_control(2,epoch=1));h.feed(h.sale_control(3,epoch=1))
        h.feed(h.sale_control(1,epoch=2));h.confirm()
        self.assertEqual(h.phase(),sell.SENT);self.assertEqual(len(h.requests),count)

    def test_candidate_windows_image_exact_base_and_tamper_guards(self):
        data=build_loot_runtime();patch.verify_loot_shop_patch(data);verify_windows_image_bytes(data)
        self.assertEqual(hashlib.sha256(data).hexdigest(),patch.LOOT_SHA256)
        from prepare_runtime import SOURCE,build_client
        original=(SOURCE/'Main.exe').read_bytes()
        current,manifest=build_client(original,regional=False)
        self.assertEqual(current,data);self.assertTrue(manifest['loot_shop'])
        old,manifest=build_client(original,loot_shop=False)
        self.assertEqual(old,arrows.build_arrow_runtime());self.assertFalse(manifest['loot_shop'])
        with self.assertRaises(ValueError):build_client(original,arrows=False,loot_shop=True)
        self.assertEqual(hashlib.sha256(arrows.build_arrow_runtime()).hexdigest(),patch.arrow.ARROW_SHA256)
        for offset in (patch.CODE_RAW,patch.CODE_RAW+patch.CODE_SIZE-1,patch.SECTION_HEADER,
                       sell.SECTION_HEADER+48,0x42d560-patch.IMAGE_BASE,buy.CODE_RAW):
            changed=bytearray(data);changed[offset]^=1
            with self.assertRaises(ValueError):patch.verify_loot_shop_patch(changed)

    def test_original_bag_selection_prices_and_single_tagged_send(self):
        for definition,price in ((2031,7),(2054,25)):
            with self.subTest(definition=definition):
                h=LootHarness(definition);h.issue();self.assertEqual(h.phase(),sell.ISSUED)
                h.select();self.assertEqual(h.c.get(h.ui+0x1128),1)
                shown=render_numbers(h.c,h.ui,0x42ff3a,0x43008d)
                self.assertEqual([r[3] for r in shown if r[0]=='0x42a110' and r[1] in (0x109,0x108)],[price,price])
                regs=(UC_X86_REG_EBX,UC_X86_REG_ESI,UC_X86_REG_EDI)
                before=[h.c.uc.reg_read(r) for r in regs];h.confirm()
                self.assertEqual(struct.unpack('<IB5I',h.requests[-1]),(0x222,1,h.loot_id,1,definition,1,h.c.get(NPC+0x48)))
                self.assertEqual([h.c.uc.reg_read(r) for r in regs],before)
                self.assertEqual(h.c.uc.reg_read(UC_X86_REG_ESP),STACK+0xf0000+20)
                n=len(h.requests);h.confirm();h.c.call(0x449be0,0x58cc88,[h.loot,definition,1,NPC])
                self.assertEqual(len(h.requests),n)

    def test_cancel_restores_count_and_clears_either_cursor_before_reopen(self):
        for definition in (2031,2054):
            with self.subTest(definition=definition):
                h=LootHarness(definition);h.issue();h.select()
                h.c.call(0x4287f0,h.ui)
                self.assertEqual(struct.unpack('<IB5I',h.requests[-1]),(0x222,2,0,1,0,0,h.c.get(NPC+0x48)))
                h.feed(h.sale_control(2))
                h.feed(batch(h.player,[event(h.player,0x39,struct.pack('<II',h.loot_id,1))]))
                h.clear_cursor();h.feed(h.sale_control(3))
                self.assertEqual(h.c.get(h.player_bag+8),h.loot)
                self.assertEqual(h.c.get(h.ui+0x1800),0)
                h.open_sale();h.feed(h.sale_control(1,2));h.select();h.confirm()
                self.assertEqual(struct.unpack('<IB5I',h.requests[-1])[2:5],(h.loot_id,2,definition))

    def test_success_cleanup_removes_only_selected_loot_and_no_freed_reads(self):
        for definition,price in ((2031,7),(2054,25)):
            with self.subTest(definition=definition):
                h=LootHarness(definition);h.issue();h.select();h.confirm()
                for off in (0x12e8,0x12f0,0x1800):h.c.put(h.ui+off,h.loot)
                h.feed(h.sale_control(2,revision=2,gold=750+price));h.clear_cursor()
                h.feed(batch(h.player,[event(h.player,0x22,struct.pack('<I',h.loot_id))]))
                self.assertEqual(h.c.get(h.player_bag+8),0)
                self.assertEqual(h.c.get(h.player_bag+4),h.food)
                reads=[]
                h.c.uc.hook_add(UC_HOOK_MEM_READ,lambda u,a,p,s,v,d:reads.append(p),begin=h.loot,end=h.loot+0xe7)
                h.c.call(0x429f20,h.ui);self.assertEqual(reads,[])
                h.feed(h.sale_control(3,revision=2,gold=750+price));self.assertEqual(h.phase(),0)

    def test_rejects_wrong_item_quantity_color_and_unscoped_writer(self):
        for mutation in ('food','quantity','color','held','wrong_npc','writer'):
            with self.subTest(mutation=mutation):
                h=LootHarness();h.issue();h.select();h.requests.clear()
                if mutation=='food':h.c.call(0x42d400,h.ui,[0x76+33,0x1cf,0,0x388])
                elif mutation=='quantity':h.c.put(h.ui+0x1128,2)
                elif mutation=='color':h.c.put(h.loot+0x9e,1,1)
                elif mutation=='held':h.c.put(h.loot+0x46,4,1)
                elif mutation=='wrong_npc':h.c.put(NPC+0x48,h.c.get(NPC+0x48)+1)
                elif mutation=='writer':
                    h.c.call(0x449be0,0x58cc88,[h.loot,2031,1,NPC]);self.assertEqual(h.requests,[]);continue
                h.confirm();self.assertEqual(h.requests,[])

    def test_fragmented_record_foreign_session_and_current_cross_version_fault(self):
        h=LootHarness();h.wallet();h.open_sale()
        h.feed(h.sale_control(1,session=99));self.assertEqual(h.phase(),sell.PENDING)
        raw=h.sale_control(1)
        for b in raw[:-1]:h.feed(bytes([b]));self.assertEqual(h.phase(),sell.PENDING)
        h.feed(raw[-1:]);self.assertEqual(h.phase(),sell.ISSUED)
        raw=bytearray(h.sale_control(2));struct.pack_into('<H',raw,5+4,2)
        h.feed(raw);self.assertEqual(h.closed,[0x1234]);self.assertEqual(h.phase(),0)

    def test_rebind_clears_private_state_and_legacy_sale_and_potions_still_work(self):
        h=LootHarness();h.issue();h.select()
        original_session_assignment(h.c,8)
        self.assertEqual(h.c.get(sell.STATE_VA+sell.LOOT_MODE),0)
        self.assertEqual(h.c.get(sell.STATE_VA+sell.LOOT_DEFINITION),0)
        # Fresh legacy sale uses exactly v2; no new mode is inferred from items.
        h=LootHarness();h.read_npc_identity(71);h.wallet();h.open_sale()
        h.feed(potions.SellHarness.sale_control(h,1))
        h.c.call(0x42d400,h.ui,[0x76+33,0x1cf,0,0x388]);h.confirm()
        self.assertEqual(struct.unpack('<IB5I',h.requests[-1])[4],135)
        h=LootHarness();h.read_npc_identity(49)
        h.issue_potions();h.select_potion(1);h.confirm_potion()
        self.assertEqual(struct.unpack_from('<I',h.requests[-1],17)[0],1)
        self.assertEqual(struct.unpack_from('<I',h.requests[-1],13)[0],193)


if __name__=='__main__':unittest.main(verbosity=2)
