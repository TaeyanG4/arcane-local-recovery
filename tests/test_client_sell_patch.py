"""Execute candidate sale bridge and original UI in isolated x86 memory."""
import hashlib
import struct
import unittest

import arcane.client_sell_patch as sell
import arcane.client_shop_patch as buy
from test_client_shop_patch import ShopHarness,build_runtime
from native_codec import OBJ,BUF,STOP,STACK
from shop_refresh_probe import NPC
from arcane.shop_protocol import sell_control,control
from arcane.world_protocol import live_item_add,event,batch,UNASSIGNED_ID
from arcane.arcane_protocol import FrameReader,frame
import test_native_inventory as inventory
from unicorn import UC_HOOK_CODE,UC_HOOK_MEM_READ
from unicorn.x86_const import (UC_X86_REG_EAX,UC_X86_REG_EBX,UC_X86_REG_ECX,UC_X86_REG_EDI,
                               UC_X86_REG_ESI,UC_X86_REG_ESP,UC_X86_REG_EIP)

FOOD_ID=100_000_100


def build_sell_runtime():
    data=bytearray(build_runtime())
    def patch(offset,old,new,reason):
        if data[offset:offset+len(old)]!=old or len(old)!=len(new):
            raise AssertionError(reason)
        data[offset:offset+len(old)]=new
    sell.apply_sell_patch(data,patch)
    return bytes(data)


class SellHarness(ShopHarness):
    def __init__(self,runtime,session_id=7,food_id=FOOD_ID,food_slot=1):
        super().__init__(build_runtime(),session_id,allow_stack_send=True)
        self.sell_labels=sell.sell_code()[1]
        self.c.uc.mem_map(sell.CODE_VA,sell.CODE_SIZE+sell.STATE_SIZE)
        self.c.uc.mem_write(sell.CODE_VA,runtime[sell.CODE_RAW:])
        self.c.extra_code_range=(buy.CODE_VA,sell.STATE_VA)
        for site,old,_ in sell.SITES:
            self.c.uc.mem_write(site,runtime[site-sell.IMAGE_BASE:site-sell.IMAGE_BASE+len(old)])
        self.read_npc_identity(71)
        self.c.put(self.ui+0x119c,self.ui+0x3004)
        self.c.put(self.ui+0x3004,0)
        if food_slot==2:
            # Align the fixture's existing potion (slot41) with a fresh DB bag.
            # Native event21 inserts into the FIRST free slot, not a wire slot.
            self.c.put(self.player_bag+4,self.potion)
            self.c.put(self.player_bag+41*4,0)
        inventory.NativeInventoryTests().dispatch(self.c,self.player,[live_item_add(self.player,
            dict(wire_id=food_id,definition_id=135,quantity=1,container=0,slot=food_slot,color=0))])
        self.food=self.c.get(self.player_bag+4*food_slot)
        assert self.food and self.c.get(self.food+0x48)==food_id
        self.food_slot=food_slot
        self.requests.clear()

    def open_sale(self):
        self.c.call(self.sell_labels['do_sell'],self.ui,[NPC,0])

    def read_npc_identity(self, creature, wire=None):
        """Decode actor fields through the original reader, keeping UI scaffolding.

        Actor definitions and item definitions use different offsets. The
        isolated registry/bag pointers remain those of ShopHarness.
        """
        from native_codec import NativeCodec
        from test_native_protocol import NativeProtocolTests
        from arcane.world_protocol import serialize_player
        actor=dict(NativeProtocolTests().character(), npc=True, creature=creature,
                   object_id=self.c.get(NPC+0x48))
        body,_=NativeCodec().read_player(serialize_player(actor) if wire is None else wire)
        assert struct.unpack_from('<I',body,0x48)[0]==self.c.get(NPC+0x48)
        self.c.uc.mem_write(NPC+0x20,body[0x20:0x24])

    def sale_control(self,kind,epoch=1,revision=1,gold=750):
        return sell_control(self.session_id,self.player,revision,gold,kind=kind,
                            epoch=epoch,npc=self.c.get(NPC+0x48))

    def issue(self,epoch=1):
        self.wallet();self.open_sale();self.feed(self.sale_control(1,epoch))

    def select(self):
        self.c.call(0x42D400,self.ui,[0x76+33*self.food_slot,0x1cf,0,0x388])

    def confirm(self):
        return self.c.call(0x42D400,self.ui,[0,0,0,0x384])

    def phase(self):return self.c.get(buy.STATE_VA+buy.PHASE)

    def read_saved_player(self, wire):
        """Use the full original reader, retaining only isolated UI scaffolding.

        The reader creates the item fields (including palette); none are
        copied from live-item fixtures. Restore the constructor/registry links
        omitted by NativeCodec, as NativeInventoryTests.fixture already does.
        """
        from test_client_identity import ClientIdentityTests
        ui_memory=bytes(self.c.uc.mem_read(OBJ+0x8000,0x8000))
        self.c.read_player(wire)
        self.c.uc.mem_write(OBJ+0x8000,ui_memory)
        self.c.uc.mem_write(OBJ+0xa000,bytes(17*4))
        ClientIdentityTests().registry_fixture(self.c)
        self.c.put(OBJ+0x34,OBJ+0xd000)
        self.player=self.c.get(OBJ+0x48)
        self.c.put(0x533510,self.player)
        self.c.call(0x4c2b00,0x58dd1c,[OBJ])
        self.c.call(0x4c2b00,0x58dd1c,[NPC])
        for container,array_offset,count_offset in ((0x4048,0x40c8,0x40cc),(0x4218,0x4298,0x429c)):
            self.c.put(OBJ+container,0x51010c)
            self.c.put(OBJ+container+0x98,OBJ)
            array=self.c.get(OBJ+array_offset)
            for slot in range(self.c.get(OBJ+count_offset)):
                item=self.c.get(array+4*slot)
                if item:
                    self.c.put(item+0x98,OBJ+container)
                    self.c.call(0x4c2b00,0x58dd1c,[item])
        self.player_bag=self.c.get(OBJ+0x40c8)
        self.food=self.c.get(self.player_bag+4*self.food_slot)
        if hasattr(self,'loot'):
            self.loot=self.c.get(self.player_bag+8)
        self.requests.clear()

    def use_original_sender(self,result):
        """Keep native432900's argument forwarding and signed result conversion."""
        self.c.uc.hook_del(self.sender['transport_hook'])
        # Session assignment fixture uses a separate connection object; wire
        # the real sender's singleton to that same connection and assigned ID.
        self.c.put(0x58CC88+4,0x150E000)
        self.c.put(0x58CC88+0xc,self.session_id)
        calls=[]
        def transport(uc,pc,size,unused):
            sp=uc.reg_read(UC_X86_REG_ESP)
            session,flag,kind,source,count=(self.c.get(sp+off) for off in (4,8,12,16,20))
            calls.append((session,flag,kind,bytes(uc.mem_read(source,count))))
            self.c.ret(20,result)
        self.c.uc.hook_add(UC_HOOK_CODE,transport,begin=0x433020,end=0x433020)
        return calls


class ClientSellPatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.runtime=build_sell_runtime()

    def test_native_actor_definition_opens_sale_and_motion_cannot_impersonate_merchant(self):
        h=SellHarness(self.runtime)
        self.assertEqual(struct.unpack('<HH',h.c.uc.mem_read(NPC+0x20,4)),(71,30))
        h.wallet();h.open_sale()
        self.assertEqual(h.requests,[struct.pack('<II',0x32c,h.c.get(NPC+0x48))])
        h=SellHarness(self.runtime);h.read_npc_identity(49)
        h.c.put(NPC+0x22,71,2)
        h.wallet();h.open_sale()
        self.assertEqual(h.requests,[])

    def test_builder_exact_base_and_tamper_rejection(self):
        sell.verify_sell_patch(self.runtime)
        self.assertEqual(len(self.runtime),sell.STATE_RAW+sell.STATE_SIZE)
        for offset in (sell.CODE_RAW,sell.STATE_RAW,0x42D560-sell.IMAGE_BASE,buy.CODE_RAW):
            altered=bytearray(self.runtime);altered[offset]^=1
            with self.assertRaises(ValueError):sell.verify_sell_patch(altered)

    def test_original_saved_food_palette_can_sell_once_but_dyes_are_rejected(self):
        from test_native_protocol import NativeProtocolTests
        from arcane.world_protocol import serialize_player
        character=NativeProtocolTests().character()
        character['items']=[dict(wire_id=FOOD_ID,definition_id=135,quantity=1,container=0,slot=1,color=0)]
        for color in (None,0,1,254):
            with self.subTest(color=color):
                h=SellHarness(self.runtime)
                h.read_saved_player(serialize_player(character))
                self.assertEqual(bytes(h.c.uc.mem_read(h.food+0x9e,1)),b'\xff')
                if color is not None:h.c.put(h.food+0x9e,color,1)
                h.issue();h.select();h.requests.clear();h.confirm();h.confirm()
                if color in (None,0):
                    self.assertEqual(h.requests,[struct.pack('<IB5I',0x222,1,FOOD_ID,1,135,1,h.c.get(NPC+0x48))])
                else:self.assertEqual(h.requests,[])

    def test_original_open_select_confirm_tag_and_abi(self):
        h=SellHarness(self.runtime);h.issue()
        self.assertEqual(h.phase(),sell.ISSUED)
        self.assertEqual(h.requests,[struct.pack('<II',0x32c,h.c.get(NPC+0x48))])
        h.select();self.assertEqual((h.c.get(h.ui+0x1128),h.c.get(h.ui+0x112c)),(1,1))
        registers=(UC_X86_REG_EBX,UC_X86_REG_ESI,UC_X86_REG_EDI)
        before=[h.c.uc.reg_read(r) for r in registers]
        h.confirm()
        self.assertEqual(h.requests[-1],struct.pack('<IB5I',0x222,1,FOOD_ID,1,135,1,h.c.get(NPC+0x48)))
        self.assertEqual(h.phase(),sell.SENT)
        self.assertEqual(h.c.get(sell.STATE_VA+sell.SCOPE),0)
        self.assertEqual([h.c.uc.reg_read(r) for r in registers],before)
        self.assertEqual(h.c.uc.reg_read(UC_X86_REG_ESP),STACK+0xf0000+20)
        count=len(h.requests);h.select();h.confirm()
        h.c.call(0x449BE0,0x58CC88,[h.food,135,1,NPC])
        self.assertEqual(len(h.requests),count)

    def test_original_do_sell_target_resolver_and_ret8_on_accept_and_reject(self):
        h=SellHarness(self.runtime)
        h.open_sale()
        self.assertEqual(h.c.uc.reg_read(UC_X86_REG_ESP),STACK+0xf0000+12)
        self.assertEqual(h.requests,[])
        h.wallet();h.c.put(OBJ+0x3cb0,h.c.get(NPC+0x48))
        h.c.uc.hook_add(UC_HOOK_CODE,lambda uc,pc,size,unused:h.c.ret(0,0),begin=0x417070,end=0x417070)
        self.assertEqual(h.c.call(0x4190A0,0,[0]),1)
        self.assertEqual(h.c.uc.reg_read(UC_X86_REG_ESP),STACK+0xf0000+4)
        self.assertEqual(h.phase(),sell.PENDING)
        self.assertEqual(h.c.get(h.ui+0x1848),0)
        self.assertEqual(h.requests,[struct.pack('<II',0x32c,h.c.get(NPC+0x48))])
        h.c.call(h.sell_labels['do_sell'],h.ui,[NPC,1])
        self.assertEqual(h.c.uc.reg_read(UC_X86_REG_ESP),STACK+0xf0000+12)
        self.assertEqual(len(h.requests),1)

    def test_original_transport_success_and_failure_for_commit_and_cancel(self):
        for verb in ('commit','cancel'):
            for result in (0,-1):
                with self.subTest(verb=verb,result=result):
                    h=SellHarness(self.runtime);h.issue();h.select()
                    calls=h.use_original_sender(result)
                    if verb=='commit':h.confirm()
                    else:h.c.call(0x4287F0,h.ui)
                    self.assertEqual(len(calls),1)
                    self.assertEqual(calls[0][:3],(h.session_id,1,1))
                    body=struct.unpack('<IB5I',calls[0][3])
                    self.assertEqual(body,(0x222,1 if verb=='commit' else 2,
                        FOOD_ID if verb=='commit' else 0,1,
                        135 if verb=='commit' else 0,1 if verb=='commit' else 0,h.c.get(NPC+0x48)))
                    self.assertEqual(h.c.uc.reg_read(UC_X86_REG_ESP),
                        STACK+0xf0000+(20 if verb=='commit' else 4))
                    self.assertEqual(h.c.get(sell.STATE_VA+sell.SCOPE),0)
                    if result<0:
                        self.assertEqual(h.phase(),0)
                        self.assertEqual(h.c.get(buy.STATE_VA+buy.VALID),0)
                        self.assertEqual(h.c.get(buy.STATE_VA+buy.SESSION),0)
                        self.assertEqual(h.closed,[0x1234])
                    else:
                        self.assertEqual(h.phase(),sell.SENT if verb=='commit' else sell.CLOSING)
                        self.assertEqual(h.closed,[])
                    h.confirm();h.c.call(0x4287F0,h.ui)
                    self.assertEqual(len(calls),1)


    def test_fragmented_open_original_cleanup_and_duplicate_does_not_rearm(self):
        h=SellHarness(self.runtime);h.wallet();h.open_sale()
        wire=h.sale_control(1)
        for byte in wire[:-1]:
            h.feed(bytes([byte]));self.assertEqual(h.phase(),sell.PENDING)
        h.feed(wire[-1:],full_cleanup=True)
        self.assertEqual(h.phase(),sell.ISSUED)
        h.select();h.confirm()
        before=len(h.requests)
        # Restore the lightweight receive stop after checking the actual full
        # archive cleanup once; subsequent calls deliberately use that mode.
        h.cleanup_stop=h.c.uc.hook_add(UC_HOOK_CODE,
            lambda uc,address,size,unused:uc.reg_write(UC_X86_REG_EIP,STOP),
            begin=0x436E7D,end=0x436E7D)
        h.feed(wire);h.confirm()
        self.assertEqual(h.phase(),sell.SENT)
        self.assertEqual(len(h.requests),before)

    def test_malformed_current_sale_controls_close_without_publishing(self):
        edits=[(4,'<H',3),(6,'<B',8),(7,'<B',0),(12,'<I',0),
               (20,'<I',0x80000000),(24,'<I',0x80000000),
               (28,'<I',0),(32,'<I',0),(36,'<I',1),(40,'<I',3),
               (44,'<I',9),(48,'<I',2)]
        for edit in edits+[None,'trailing']:
            with self.subTest(edit=edit):
                h=SellHarness(self.runtime);h.wallet();h.open_sale()
                payload=bytearray(next(FrameReader().feed(h.sale_control(1)))[1])
                if edit is None:payload.pop()
                elif edit=='trailing':payload.append(0)
                else:
                    offset,fmt,value=edit;struct.pack_into(fmt,payload,offset,value)
                h.feed(frame(b'#',bytes(payload)))
                self.assertEqual(h.closed,[0x1234])
                self.assertEqual(h.phase(),0)
                self.assertEqual(h.c.get(buy.STATE_VA+buy.VALID),0)
                self.assertEqual(h.c.get(buy.STATE_VA+buy.GOLD),750)
                self.assertEqual(h.c.get(buy.STATE_VA+buy.HIGH_EPOCH),0)

    def test_foreign_stale_and_coalesced_sale_controls(self):
        h=SellHarness(self.runtime);h.wallet(revision=3);h.open_sale()
        for fields in [dict(session=h.session_id+1,owner=h.player,revision=3),
                       dict(session=h.session_id,owner=h.player+1,revision=3),
                       dict(session=h.session_id,owner=h.player,revision=2)]:
            h.feed(sell_control(gold=750,kind=1,epoch=1,npc=h.c.get(NPC+0x48),**fields))
            self.assertEqual(h.phase(),sell.PENDING)
            self.assertEqual(h.closed,[])
        h.feed(h.sale_control(1,revision=3)+h.sale_control(2,revision=3)+h.sale_control(3,revision=3))
        self.assertEqual(h.phase(),0)
        self.assertEqual(h.c.get(buy.STATE_VA+buy.HIGH_EPOCH),1)
        h.open_sale();h.feed(h.sale_control(1,epoch=2,revision=3))
        h.feed(h.sale_control(2,epoch=1,revision=3)+h.sale_control(3,epoch=1,revision=3))
        self.assertEqual(h.phase(),sell.ISSUED)
        self.assertEqual(h.closed,[])

    def test_local_cancel_server_close_barrier_and_same_item_reopen(self):
        h=SellHarness(self.runtime);h.issue();h.select();h.requests.clear()
        h.c.call(0x4287F0,h.ui)
        self.assertEqual(h.phase(),sell.CLOSING)
        self.assertEqual(h.requests,[struct.pack('<IB5I',0x222,2,0,1,0,0,h.c.get(NPC+0x48))])
        h.c.call(0x4287F0,h.ui);self.assertEqual(len(h.requests),1)
        h.feed(h.sale_control(3));self.assertEqual(h.phase(),sell.CLOSING)
        h.open_sale();h.select();h.confirm();self.assertEqual(len(h.requests),1)
        h.feed(h.sale_control(2));self.assertEqual(h.phase(),sell.CLOSING)
        h.feed(batch(h.player,[event(h.player,0x39,struct.pack('<II',FOOD_ID,1)),
            event(h.player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,135,1,h.player))]))
        h.feed(h.sale_control(3));self.assertEqual(h.phase(),0)
        h.open_sale();h.feed(h.sale_control(1,2));self.assertEqual(h.phase(),sell.ISSUED)
        h.feed(h.sale_control(2,1));h.feed(h.sale_control(3,1));self.assertEqual(h.phase(),sell.ISSUED)
        h.select();h.confirm()
        self.assertEqual(struct.unpack('<IB5I',h.requests[-1]),(0x222,1,FOOD_ID,2,135,1,h.c.get(NPC+0x48)))

    def test_pending_aborted_and_close_before_open_tombstone(self):
        h=SellHarness(self.runtime);h.wallet();h.open_sale();h.requests.clear()
        h.c.call(0x4287F0,h.ui);self.assertEqual(h.phase(),sell.ABORTED)
        self.assertEqual(h.requests,[])
        h.feed(h.sale_control(1,5));self.assertEqual(h.phase(),sell.CLOSING)
        self.assertEqual(struct.unpack('<IB5I',h.requests[0])[1:4],(2,0,5))
        h.feed(h.sale_control(2,5));h.feed(h.sale_control(3,5));self.assertEqual(h.phase(),0)
        h.open_sale();h.requests.clear()
        h.feed(h.sale_control(2,6));self.assertEqual(h.phase(),sell.CLOSING)
        h.feed(h.sale_control(1,6));self.assertEqual(h.phase(),sell.CLOSING)
        h.feed(h.sale_control(3,6));self.assertEqual(h.phase(),0)
        self.assertEqual(h.requests,[])

    def test_count_cleanup_success_removal_and_no_freed_cursor_read(self):
        h=SellHarness(self.runtime);h.issue();h.select();h.confirm();h.requests.clear()
        h.c.put(h.ui+0x11a8,h.ui+0x3200);h.c.put(h.ui+0x3200,1)
        for off in (0x12e8,0x12f0,0x1800):h.c.put(h.ui+off,h.food)
        h.feed(h.sale_control(2,revision=2,gold=758))
        self.assertEqual(h.requests,[])
        h.feed(batch(h.player,[event(h.player,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,135,1,h.player)),
                               event(h.player,0x22,struct.pack('<I',FOOD_ID))]))
        self.assertEqual(h.c.get(h.player_bag+4),0)
        self.assertEqual([h.c.get(h.ui+off) for off in (0x12e8,0x12f0,0x1800)],[0,0,0])
        reads=[]
        h.c.uc.hook_add(UC_HOOK_MEM_READ,lambda uc,access,address,size,value,unused:reads.append(address),begin=h.food,end=h.food+0xe7)
        h.c.call(0x429F20,h.ui);self.assertEqual(reads,[])
        h.feed(h.sale_control(3,revision=2,gold=758))
        self.assertEqual(h.phase(),0);self.assertEqual(h.c.get(buy.STATE_VA+buy.GOLD),758)

    def test_buy_and_inventory_send_are_blocked_until_sale_cleanup(self):
        h=SellHarness(self.runtime);h.issue();h.requests.clear()
        h.open()
        h.c.call(0x449940,0x58cc88,[h.food,1])
        self.assertEqual(h.requests,[])
        h.select();h.confirm()
        self.assertEqual(len(h.requests),1)
        h.open();self.assertEqual(len(h.requests),1)
        h.feed(h.sale_control(2));h.open();self.assertEqual(len(h.requests),1)
        h.feed(h.sale_control(3));h.open()
        self.assertEqual(h.requests[-1],struct.pack('<II',0x32c,h.c.get(NPC+0x48)))
        self.assertEqual(h.phase(),1)  # Kelly v1 pending phase.

    def test_scope_identity_changes_and_raw_packets_cannot_be_retagged(self):
        for offset in (buy.SESSION,buy.FIELD,buy.OWNER_ID,buy.QUOTE_EPOCH):
            with self.subTest(offset=offset):
                h=SellHarness(self.runtime);h.issue();h.select();h.requests.clear()
                def change(uc,pc,size,unused):
                    address=buy.STATE_VA+offset
                    h.c.put(address,h.c.get(address)+1)
                hook=h.c.uc.hook_add(UC_HOOK_CODE,change,begin=0x449cb1,end=0x449cb1)
                h.confirm();h.c.uc.hook_del(hook)
                self.assertEqual(h.requests,[])
                self.assertEqual(h.c.get(sell.STATE_VA+sell.SCOPE),0)

    def test_runtime_builder_sale_and_rollback_are_exact(self):
        from prepare_runtime import build_client,SOURCE
        original=(SOURCE/'Main.exe').read_bytes()
        data,manifest=build_client(original,potions=False)
        self.assertTrue(manifest['sell'])
        self.assertEqual(data,self.runtime)
        old,manifest=build_client(original,sell=False)
        self.assertFalse(manifest['sell'])
        buy.verify_shop_patch(old,require_fingerprint=True)
        with self.assertRaises(ValueError):build_client(original,shop=False,sell=True)


class ClientSellTcpTests(unittest.TestCase):
    def test_native_cancel_reopen_sale_and_duplicate_over_real_loopback(self):
        import socket
        import tempfile
        from pathlib import Path
        from arcane.character_store import CharacterStore
        from arcane.local_probe import create_server
        from arcane.world_protocol import serialize_player
        from test_local_world import APPEARANCE,target_action
        from test_named_npcs import place_for_npc
        from test_native_menu import READY,body_request
        from test_local_login import LOGIN_WIRE,receive_wire
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'sale.sqlite3'
            store=CharacterStore(path)
            c=store.claim_grant(store.create(0,'SaleTCP',APPEARANCE)['id'])
            with store.connect() as db:
                food=store._allocate_wire_id(db)
                db.execute("INSERT INTO items VALUES(?,?,135,1,0,2,0,'sale-tcp')",(food,c['id']))
                db.execute('UPDATE characters SET gold=500')
            c=place_for_npc(store,c['id'],'K07/food')
            olga=next(n['wire_id'] for n in store.ensure_npcs(c['id'],'K07') if n['npc_key']=='K07/food')
            server=create_server(port=0,logger=lambda _:None,save_path=path,
                                 native_dialogue=True,native_shop=True,native_sell=True)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                session=struct.unpack_from('<I',receive_wire(sock),6)[0]
                sock.sendall(LOGIN_WIRE);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                receive_wire(sock);receive_wire(sock)
                sock.sendall(frame(b'#',READY))
                h=SellHarness(build_sell_runtime(),session,food,2)
                h.identity(c['object_id'],olga)
                h.c.call(0x4c2b00,0x58dd1c,[OBJ])
                h.feed(receive_wire(sock))
                for cancel in (True,False):
                    sock.sendall(frame(b'#',target_action(2,olga)))
                    self.assertIn('닭고기 판매'.encode('cp949'),receive_wire(sock))
                    sock.sendall(frame(b'#',body_request('닭고기 판매')))
                    self.assertIn(b'DoSell();',receive_wire(sock))
                    h.open_sale();sock.sendall(frame(b'#',h.requests[-1]))
                    h.feed(receive_wire(sock));h.select()
                    if cancel:h.c.call(0x4287f0,h.ui)
                    else:h.confirm()
                    request=h.requests[-1]
                    self.assertEqual(struct.unpack('<IB5I',request)[1],2 if cancel else 1)
                    # Split the request, then replay it. One quote commits once.
                    wire=frame(b'#',request)
                    sock.sendall(wire[:8]);sock.sendall(wire[8:]+wire)
                    close,cleanup,closed=(receive_wire(sock) for _ in range(3))
                    h.feed(close);h.feed(cleanup);h.feed(closed)
                    receive_wire(sock);receive_wire(sock)  # menu close + notice
                    sock.sendall(frame(b'#',struct.pack('<I',0x383)))
                    self.assertEqual(h.phase(),0)
                    saved=store.get(0)
                    self.assertEqual(saved['gold'],500 if cancel else 508)
                    self.assertEqual(h.c.get(buy.STATE_VA+buy.GOLD),saved['gold'])
                    self.assertEqual(any(i['wire_id']==food for i in saved['items']),cancel)
                    self.assertEqual(bool(h.c.get(h.player_bag+8)),cancel)
                with store.connect() as db:
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM trade_receipts').fetchone()[0],1)
            finally:
                if sock is not None:sock.close()
                server.shutdown();server.server_close()
            server=create_server(port=0,logger=lambda _:None,save_path=path,
                                 native_dialogue=True,native_shop=True,native_sell=True)
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock);sock.sendall(LOGIN_WIRE);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                self.assertIn(serialize_player(store.get(0)),receive_wire(sock))
            finally:
                sock.close();server.shutdown();server.server_close()


if __name__=='__main__':unittest.main()
