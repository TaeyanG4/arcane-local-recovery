"""Actual SHOP x86 wrappers in isolated Unicorn memory; no game GUI."""
import hashlib
import contextlib
import io
import re
import runpy
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tools/pydeps'),str(ROOT/'inspection/shop-protocol-research')]

from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
from unicorn.x86_const import (UC_X86_REG_EAX,UC_X86_REG_EBX,UC_X86_REG_EBP,UC_X86_REG_EDX,
                               UC_X86_REG_EIP,UC_X86_REG_ESI,UC_X86_REG_ESP)

from arcane.arcane_protocol import FrameReader, frame
from arcane.character_store import CharacterStore
from arcane.client_input_patch import apply_input_patch
from arcane.client_dialog_patch import apply_dialog_patch
from arcane.client_arrival_patch import apply_arrival_patch, ARRIVAL_SHA256
from arcane.client_shop_patch import (CODE_VA,CODE_RVA,SECTION_SIZE,STATE_VA,IMAGE_BASE,
                               SITES,SESSION,OWNER_PTR,OWNER_ID,FIELD,VALID,GOLD,PHASE,HIGH_EPOCH,STOCK,
                               shop_code,apply_shop_patch,verify_shop_patch,verify_shop_off)
from native_codec import BUF,OBJ,STOP
from shop_control_probe import original_session_assignment
from shop_coin_probe import sender_boundary, render_numbers
from shop_refresh_probe import prepare, NPC, BAG
from arcane.shop_protocol import control, stock_snapshot, clear_stock
from arcane.local_probe import create_server
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import APPEARANCE, target_action
from test_native_menu import READY, body_request


def build_runtime(shop=True):
    original=(ROOT/'inspection/extracted/Program_Executable_Files/Main.exe').read_bytes()
    assert hashlib.sha256(original).hexdigest()==\
        'ec18c52895e2726bd4619ed3ced517f9d8813d6615d6007fe2b51100902c3f6a'
    data=bytearray(original)
    def patch(offset,old,new,reason):
        if data[offset:offset+len(old)]!=old or len(old)!=len(new):
            raise AssertionError(f'unexpected patch input at {offset:#x}: {reason}')
        data[offset:offset+len(old)]=new
    patch(0xb25ed,b'\x74\x2f',b'\xeb\x2f','installation check')
    for match in re.finditer(rb'(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9.])',original):
        ip=match.group()
        if all(int(x)<=255 for x in ip.split(b'.')) and len(ip)>=9:
            patch(match.start(),ip,b'127.0.0.1'.ljust(len(ip),b'\0'),'loopback')
    apply_input_patch(data,patch)
    apply_dialog_patch(data,patch)
    apply_arrival_patch(data,patch)
    assert hashlib.sha256(data).hexdigest()==ARRIVAL_SHA256
    if shop:
        apply_shop_patch(data,patch)
        verify_shop_patch(data)
    else:
        verify_shop_off(data)
    return bytes(data)


class ShopHarness:
    def __init__(self,runtime,session_id=7,allow_stack_send=False):
        self.c,self.ui,self.player_bag,self.potion,_=prepare(False)
        self.labels=shop_code()[1]
        self.sender=sender_boundary(self.c,allow_stack_send=allow_stack_send)
        self.requests=self.sender['sent']
        self.c.extra_code_range=(CODE_VA,CODE_VA+SECTION_SIZE)
        self.c.uc.mem_map(CODE_VA,2*SECTION_SIZE)
        self.c.uc.mem_write(CODE_VA,runtime[0x16B000:0x16D000])
        for site,old,_ in SITES:
            self.c.uc.mem_write(site,runtime[site-IMAGE_BASE:site-IMAGE_BASE+len(old)])
        self.c.put(0x58CCE4,0x150D000)
        self.player=self.c.get(OBJ+0x48)
        self.c.put(self.ui+0x118C,self.ui+0x3000)
        self.cleanup_stop=self.c.uc.hook_add(UC_HOOK_CODE,
            lambda uc,address,size,unused:uc.reg_write(UC_X86_REG_EIP,STOP),
            begin=0x436E7D,end=0x436E7D)
        assert original_session_assignment(self.c,session_id)==session_id
        assert self.c.get(STATE_VA+SESSION)==session_id
        self.session_id=session_id
        self.socket=0x150F000
        self.c.put(self.socket+4,0x1234)
        self.c.put(0x50E6F0,0x50DFD0)
        self.closed=[]
        def closesocket(uc,address,size,unused):
            self.closed.append(self.c.get(uc.reg_read(UC_X86_REG_ESP)+4))
            self.c.ret(4,0)
        self.c.uc.hook_add(UC_HOOK_CODE,closesocket,begin=0x50DFD0,end=0x50DFD0)
        self.reader=FrameReader()

    def feed(self,wire,full_cleanup=False):
        for marker,payload in self.reader.feed(wire):
            assert marker==b'#'
            self.c.uc.mem_write(BUF,payload)
            stack=0x20E0000
            self.c.uc.mem_write(stack,bytes(0x100))
            self.c.put(stack+0x60,BUF)
            self.c.put(stack+0x64,BUF+len(payload))
            self.c.put(stack+0x3C+0x14,1)
            self.c.put(stack+0x3C+0x24,BUF)
            self.c.put(stack+0x3C+0x28,BUF+len(payload))
            if full_cleanup:
                self.c.put(stack+0xA8,0)
                self.c.put(stack+0xB4,STOP)
                self.c.uc.hook_del(self.cleanup_stop)
            for reg,value in ((UC_X86_REG_ESP,stack),(UC_X86_REG_EAX,BUF),
                              (UC_X86_REG_EDX,BUF+len(payload)),
                              (UC_X86_REG_ESI,0x58CC88),(UC_X86_REG_EBP,0)):
                self.c.uc.reg_write(reg,value)
            self.c.uc.emu_start(0x43608E,STOP,count=200000)
            assert self.c.uc.reg_read(UC_X86_REG_EIP)==STOP
            assert self.c.get(stack+0x60)==BUF+len(payload)
            if full_cleanup:
                assert self.c.uc.reg_read(UC_X86_REG_ESP)==stack+0xC8

    def wallet(self,gold=750,revision=1):
        self.feed(control(self.session_id,self.player,revision,gold))

    def identity(self,player_id,npc_id):
        self.c.put(OBJ+0x48,player_id)
        self.c.put(0x533510,player_id)
        self.c.put(NPC+0x48,npc_id)
        self.c.call(0x4C2B00,0x58DD1C,[NPC])
        self.player=player_id

    def open(self):
        self.c.call(self.labels['do_buy'],self.ui,[NPC])


class ClientShopPatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime=build_runtime()

    def test_shop_off_runtime_is_exact_batch10(self):
        off=build_runtime(shop=False)
        self.assertEqual(hashlib.sha256(off).hexdigest(),ARRIVAL_SHA256)

    def test_private_receive_open_confirm_close_and_tombstone(self):
        h=ShopHarness(self.runtime)
        wallet=control(7,h.player,1,750)
        h.feed(wallet[:13])
        self.assertEqual(h.c.get(STATE_VA+VALID),0)
        h.feed(wallet[13:])
        self.assertEqual(h.c.get(STATE_VA+GOLD),750)
        self.assertEqual(h.c.get(STATE_VA+VALID),1)
        self.assertEqual(h.c.call(h.labels['hud_a'],h.c.get(0x58CCC0),[0]),750)
        h.open()
        self.assertEqual(h.c.get(STATE_VA+PHASE),1)
        self.assertEqual(h.requests,[struct.pack('<II',0x32c,h.c.get(NPC+0x48))])
        stock_id=70_000_001
        h.feed(control(7,h.player,1,750,epoch=1,npc=h.c.get(NPC+0x48),
                       stock=stock_id,maximum=3))
        self.assertEqual(h.c.get(STATE_VA+PHASE),2)
        h.feed(stock_snapshot(h.player,h.c.get(NPC+0x48),stock_id,3))
        stock=h.c.get(BAG)
        self.assertEqual(h.c.get(stock+0x48),stock_id)
        h.c.put(h.ui+0x1128,2)
        h.c.put(h.ui+0x112C,0)
        h.c.put(h.ui+0x1130,stock_id)
        shown=render_numbers(h.c,h.ui,0x42FDD4,0x42FF3A)
        self.assertEqual([row[3] for row in shown if row[0]=='0x42a110'
                          and row[1] in (0x104,0x103)],[50,50])
        self.assertEqual([row[3] for row in shown if row[0]=='0x42a110'
                          and row[1] in (0x147,0x146)],[750,750])
        h.c.call(0x42C7C0,h.ui,[0,0,0,0x258])
        self.assertEqual(h.c.get(STATE_VA+PHASE),3)
        self.assertEqual(len(h.requests),2)
        h.c.call(0x42C7C0,h.ui,[0,0,0,0x258])
        self.assertEqual(len(h.requests),2)
        h.c.put(h.ui+0x11A8,h.ui+0x3200)
        h.c.put(h.ui+0x3200,1)
        for off in (0x12E8,0x12F0,0x1800):h.c.put(h.ui+off,stock)
        h.feed(control(7,h.player,2,700,kind=2,epoch=1,
                       npc=h.c.get(NPC+0x48),stock=stock_id))
        self.assertEqual(h.c.get(STATE_VA+PHASE),0)
        self.assertEqual(h.c.get(STATE_VA+GOLD),700)
        self.assertEqual(h.c.get(STATE_VA+HIGH_EPOCH),1)
        h.feed(clear_stock(h.player,h.c.get(NPC+0x48)))
        self.assertEqual(tuple(h.c.get(h.ui+off) for off in
                               (0x12E8,0x12F0,0x1800)),(0,0,0))
        self.assertEqual(h.c.get(BAG),0)
        self.assertEqual(h.c.get(h.player_bag+41*4),h.potion)
        old_reads=[]
        h.c.uc.hook_add(UC_HOOK_MEM_READ,
            lambda uc,access,address,size,value,unused:old_reads.append(address),
            begin=stock,end=stock+0xE7)
        h.c.call(0x429F20,h.ui)
        self.assertEqual(old_reads,[])
        h.feed(control(7,h.player,1,750,epoch=1,npc=h.c.get(NPC+0x48),
                       stock=stock_id,maximum=3))
        self.assertEqual(h.c.get(STATE_VA+PHASE),0)
        h.open()
        self.assertEqual(h.c.get(STATE_VA+PHASE),1)
        second_id=stock_id+1
        h.feed(control(7,h.player,2,700,epoch=2,npc=h.c.get(NPC+0x48),
                       stock=second_id,maximum=2))
        h.feed(stock_snapshot(h.player,h.c.get(NPC+0x48),second_id,2))
        h.feed(control(7,h.player,2,700,kind=2,epoch=1,
                       npc=h.c.get(NPC+0x48),stock=stock_id))
        self.assertEqual((h.c.get(STATE_VA+PHASE),h.c.get(STATE_VA+STOCK)),(2,second_id))
        h.c.put(h.ui+0x1128,1)
        h.c.put(h.ui+0x112C,0)
        h.c.put(h.ui+0x1130,second_id)
        h.c.call(0x42C7C0,h.ui,[0,0,0,0x258])
        self.assertEqual(len(h.requests),4)
        self.assertEqual(struct.unpack_from('<I',h.requests[-1])[0],0x221)

    def test_no_wallet_cannot_open_or_send(self):
        h=ShopHarness(self.runtime)
        h.open()
        self.assertEqual(h.c.get(STATE_VA+PHASE),0)
        self.assertEqual(h.requests,[])
        h.wallet(24)
        h.open()
        self.assertEqual(h.c.get(STATE_VA+PHASE),1)
        self.assertEqual(len(h.requests),1)
        npc=h.c.get(NPC+0x48)
        h.feed(control(7,h.player,1,24,kind=2,epoch=1,
                       npc=npc,stock=70_000_009))
        self.assertEqual(h.c.get(STATE_VA+PHASE),0)
        self.assertEqual(h.c.get(h.ui+0x3000),0)
        h.feed(clear_stock(h.player,npc))
        h.feed(control(7,h.player,1,24,epoch=1,npc=npc,
                       stock=70_000_009,maximum=1))
        self.assertEqual(h.c.get(STATE_VA+PHASE),0)

    def test_discount_effect_changes_native_price_and_blocks_confirm(self):
        h=ShopHarness(self.runtime)
        h.wallet();h.open()
        npc=h.c.get(NPC+0x48);stock_id=70_000_101
        h.feed(control(7,h.player,1,750,epoch=1,npc=npc,stock=stock_id,maximum=3))
        h.feed(stock_snapshot(h.player,npc,stock_id,3))
        h.c.put(h.ui+0x1128,2);h.c.put(h.ui+0x112C,0);h.c.put(h.ui+0x1130,stock_id)
        # A synthetic active-effect node, walked by the unchanged native
        # effect lookup and price renderer. This is not a newly supported spell.
        effects=h.c.get(OBJ+0x49D0)
        self.assertTrue(effects)
        node=h.c.heap;h.c.heap+=32
        value=h.c.heap;h.c.heap+=32
        h.c.uc.mem_write(node,bytes(32));h.c.uc.mem_write(value,bytes(32))
        h.c.put(node,h.c.get(effects+0x10));h.c.put(node+8,value)
        h.c.put(value,0x4C6);h.c.put(effects+0x10,node)
        self.assertEqual(h.c.call(0x47CD20,effects,[0x4C6]),value)
        shown=render_numbers(h.c,h.ui,0x42FDD4,0x42FF3A)
        prices=[row[3] for row in shown if row[0]=='0x42a110' and row[1] in (0x104,0x103)]
        self.assertNotEqual(prices,[50,50])
        h.c.call(0x42C7C0,h.ui,[0,0,0,0x258])
        self.assertEqual(len(h.requests),1,'discounted displayed price must not send a fixed-price purchase')

    def test_receive_reaches_original_archive_and_frame_cleanup(self):
        h=ShopHarness(self.runtime)
        h.feed(control(7,h.player,1,750),full_cleanup=True)
        self.assertEqual((h.c.get(STATE_VA+VALID),h.c.get(STATE_VA+GOLD)),
                         (1,750))

    def test_two_hud_calls_emit_all_ten_digits_at_original_coordinates(self):
        h=ShopHarness(self.runtime)
        h.wallet(2_147_483_647)
        captured=[]
        def gdi(cleanup,result):
            def callback(uc,address,size,unused):h.c.ret(cleanup,result)
            return callback
        def text_out(uc,address,size,unused):
            sp=uc.reg_read(UC_X86_REG_ESP)
            x,y,ptr,count=(h.c.get(sp+i) for i in (8,12,16,20))
            captured.append((x,y,bytes(uc.mem_read(ptr,count))))
            h.c.ret(20,1)
        for iat,target,callback in ((0x50E078,0x50DF40,gdi(8,1)),
                                    (0x50E070,0x50DF50,gdi(8,0)),
                                    (0x50E0B0,0x50DF60,text_out)):
            h.c.put(iat,target)
            h.c.uc.hook_add(UC_HOOK_CODE,callback,begin=target,end=target)
        for start,end in ((0x42FEFE,0x42FF3A),(0x430051,0x43008D)):
            h.c.uc.reg_write(UC_X86_REG_ESP,0x20EFFF0)
            h.c.uc.reg_write(UC_X86_REG_ESI,h.ui)
            h.c.uc.reg_write(UC_X86_REG_EBX,0)
            h.c.uc.emu_start(start,end,count=100000)
            self.assertEqual(h.c.uc.reg_read(UC_X86_REG_EIP),end)
        self.assertEqual(captured,[(0x147,0x217,b'2147483647'),
                                   (0x146,0x216,b'2147483647'),
                                   (0x13D,0x217,b'2147483647'),
                                   (0x13C,0x216,b'2147483647')])

    @unittest.skipUnless(sys.platform=='win32','offscreen Windows GDI font check')
    def test_original_hud_font_draws_ten_digits_inside_render_surface(self):
        # 4be821 installs "System" as string-table entry7; 427b87..427bf3
        # creates the HUD font at -trunc(11*LOGPIXELSY/72), weight400.
        # 42f325 selects that font before both money calls. Use a memory DC:
        # this neither opens a window nor reads the desktop/game process.
        import ctypes as ct
        from ctypes import wintypes as wt
        import pefile
        original=(ROOT/'inspection/extracted/Program_Executable_Files/Main.exe').read_bytes()
        pe=pefile.PE(data=original)
        font_offset=pe.get_offset_from_rva(0x55B0B4-IMAGE_BASE)
        self.assertEqual(original[font_offset:font_offset+7],b'System\0')
        self.assertEqual(original[0xBE821:0xBE829],bytes.fromhex('68b4b055008d481c'))
        gdi=ct.WinDLL('gdi32',use_last_error=True)
        for name,args,result in (
            ('CreateCompatibleDC',[wt.HDC],wt.HDC),
            ('CreateFontW',[ct.c_int]*5+[wt.DWORD]*8+[wt.LPCWSTR],wt.HANDLE),
            ('CreateDIBSection',[wt.HDC,ct.c_void_p,wt.UINT,ct.c_void_p,wt.HANDLE,wt.DWORD],wt.HANDLE),
            ('SelectObject',[wt.HDC,wt.HANDLE],wt.HANDLE),
            ('GetDeviceCaps',[wt.HDC,ct.c_int],ct.c_int),
            ('GetTextExtentPoint32A',[wt.HDC,ct.c_char_p,ct.c_int,ct.POINTER(wt.SIZE)],wt.BOOL),
            ('TextOutA',[wt.HDC,ct.c_int,ct.c_int,ct.c_char_p,ct.c_int],wt.BOOL),
            ('SetTextColor',[wt.HDC,wt.DWORD],wt.DWORD),
            ('SetBkMode',[wt.HDC,ct.c_int],ct.c_int),
            ('DeleteObject',[wt.HANDLE],wt.BOOL),
            ('DeleteDC',[wt.HDC],wt.BOOL),
            ('GdiFlush',[],wt.BOOL)):
            api=getattr(gdi,name);api.argtypes=args;api.restype=result
        dc=gdi.CreateCompatibleDC(None)
        self.assertTrue(dc)
        font=bitmap=old_font=old_bitmap=None
        try:
            dpi=gdi.GetDeviceCaps(dc,90)
            height=-int(11*dpi/72)
            font=gdi.CreateFontW(height,0,0,0,400,0,0,0,1,2,1,0,0,'System')
            self.assertTrue(font)
            # BITMAPINFOHEADER with negative height creates top-down pixels.
            info=ct.create_string_buffer(struct.pack('<IiiHHIIiiII',
                40,800,-600,1,32,0,800*600*4,0,0,0,0))
            pixels=ct.c_void_p()
            bitmap=gdi.CreateDIBSection(dc,info,0,ct.byref(pixels),None,0)
            self.assertTrue(bitmap and pixels.value)
            old_bitmap=gdi.SelectObject(dc,bitmap)
            old_font=gdi.SelectObject(dc,font)
            gdi.SetBkMode(dc,1);gdi.SetTextColor(dc,0xFFFFFF)
            value=b'2147483647'
            size=wt.SIZE()
            self.assertTrue(gdi.GetTextExtentPoint32A(dc,value,len(value),ct.byref(size)))
            self.assertGreater(size.cx,0);self.assertGreater(size.cy,0)
            for x,y in ((0x147,0x217),(0x146,0x216),(0x13D,0x217),(0x13C,0x216)):
                with self.subTest(dpi=dpi,x=x,y=y,width=size.cx,height=size.cy):
                    self.assertLessEqual(x+size.cx,800)
                    self.assertLessEqual(y+size.cy,600)
                    ct.memset(pixels,0,800*600*4)
                    self.assertTrue(gdi.TextOutA(dc,x,y,value,len(value)))
                    self.assertTrue(gdi.GdiFlush())
                    raw=ct.string_at(pixels,800*600*4)
                    ink=[i//4 for i in range(0,len(raw),4) if raw[i:i+3]!=b'\0\0\0']
                    self.assertTrue(ink)
                    self.assertGreaterEqual(min(i%800 for i in ink),x)
                    self.assertLess(max(i%800 for i in ink),x+size.cx)
                    self.assertGreaterEqual(min(i//800 for i in ink),y)
                    self.assertLess(max(i//800 for i in ink),y+size.cy)
        finally:
            if old_font:gdi.SelectObject(dc,old_font)
            if old_bitmap:gdi.SelectObject(dc,old_bitmap)
            if font:gdi.DeleteObject(font)
            if bitmap:gdi.DeleteObject(bitmap)
            gdi.DeleteDC(dc)

    def test_invalid_record_fails_closed_and_nonmagic_dispatches(self):
        h=ShopHarness(self.runtime)
        malformed=bytearray(control(7,h.player,1,750))
        malformed[5+4]=2  # unsupported SHOP version
        h.feed(bytes(malformed),full_cleanup=True)
        self.assertEqual((h.c.get(STATE_VA+SESSION),h.c.get(STATE_VA+VALID)),(0,0))
        self.assertEqual(h.closed,[0x1234])
        self.assertEqual((h.c.get(h.socket+4),h.c.get(h.socket+0xC)),
                         (0xFFFFFFFF,0xFFFFFFFF))
        h.open()
        self.assertEqual(h.requests,[])

        other=ShopHarness(self.runtime)
        other.wallet()
        other.feed(frame(b'#',struct.pack('<I',0x5000)),full_cleanup=True)
        self.assertEqual((other.c.get(STATE_VA+VALID),other.closed),(1,[]))

    def test_old_foreign_duplicate_and_map_invalidation(self):
        h=ShopHarness(self.runtime)
        h.wallet(750,10)
        h.feed(control(6,h.player,11,600))
        h.feed(control(7,h.player+1,11,600))
        h.feed(control(7,h.player,9,600))
        self.assertEqual((h.c.get(STATE_VA+GOLD),h.closed),(750,[]))
        h.open()
        npc=h.c.get(NPC+0x48)
        quote=control(7,h.player,10,750,epoch=1,npc=npc,stock=70_000_001,maximum=3)
        h.feed(quote);h.feed(quote)
        self.assertEqual(h.c.get(STATE_VA+PHASE),2)
        h.feed(control(7,h.player,11,700,kind=2,epoch=1,npc=npc,stock=70_000_001))
        self.assertEqual((h.c.get(STATE_VA+PHASE),h.c.get(STATE_VA+HIGH_EPOCH)),(0,1))
        h.c.put(0x58CCE4,0x150E000)
        self.assertEqual(h.c.call(h.labels['hud_a'],h.c.get(0x58CCC0),[0]),0)
        self.assertEqual(h.c.get(STATE_VA+VALID),0)
        h.c.put(0x58CCE4,0x150D000)
        h.feed(quote)
        self.assertEqual((h.c.get(STATE_VA+PHASE),h.c.get(STATE_VA+HIGH_EPOCH)),(0,1))
        h.feed(control(7,h.player,10,750))
        self.assertEqual(h.c.get(STATE_VA+VALID),0)

    def test_same_revision_gold_conflict_and_short_control_close_transport(self):
        for mutate in ('gold','length'):
            with self.subTest(mutate=mutate):
                h=ShopHarness(self.runtime)
                h.wallet(750,10)
                bad=(control(7,h.player,10,749) if mutate=='gold' else
                     frame(b'#',control(7,h.player,10,750)[5:-1]))
                h.feed(bad,full_cleanup=True)
                self.assertEqual(h.closed,[0x1234])
                self.assertEqual(h.c.get(STATE_VA+VALID),0)

    def test_session_reassignment_during_world_closes_old_socket(self):
        h=ShopHarness(self.runtime)
        h.wallet()
        h.c.uc.mem_write(BUF,frame(b'%',b'D'+struct.pack('<I',8)))
        h.c.uc.reg_write(UC_X86_REG_EAX,BUF)
        h.c.uc.reg_write(UC_X86_REG_ESI,0x150E000)
        h.c.uc.reg_write(UC_X86_REG_ESP,0x20E0000)
        stop=h.c.uc.hook_add(UC_HOOK_CODE,
            lambda uc,address,size,unused:uc.reg_write(UC_X86_REG_EIP,STOP),
            begin=0x433CA9,end=0x433CA9)
        try:h.c.uc.emu_start(0x433C82,STOP,count=10000)
        finally:h.c.uc.hook_del(stop)
        self.assertEqual(h.closed,[0x1234])
        self.assertEqual(h.c.get(STATE_VA+VALID),0)

    def test_original_script_source_and_cached_do_buy_reexecution(self):
        with contextlib.chdir(ROOT),contextlib.redirect_stdout(io.StringIO()):
            scope=runpy.run_path(str(ROOT/'inspection/astra-native-economy/setevent_probe.py'))
        c=scope['c'];player=scope['PLAYER'];npc=scope['NPC']
        c.uc.mem_map(CODE_VA,2*SECTION_SIZE)
        c.uc.mem_write(CODE_VA,self.runtime[0x16B000:0x16D000])
        for site,old,_ in SITES:
            c.uc.mem_write(site,self.runtime[site-IMAGE_BASE:site-IMAGE_BASE+len(old)])
        c.extra_code_range=(CODE_VA,CODE_VA+SECTION_SIZE)
        c.put(0x58CCC0,player)
        c.put(0x58CC84,scope['UI'])
        c.put(scope['UI']+0x118C,scope['UI']+0x3000)
        c.put(0x533510,c.get(player+0x48))
        c.put(0x58CCE4,0x150D000)
        c.uc.hook_add(UC_HOOK_CODE,
            lambda uc,address,size,unused:c.ret(4),begin=0x4030C0,end=0x4030C0)
        for off,value in ((SESSION,7),(OWNER_PTR,player),
                          (OWNER_ID,c.get(player+0x48)),(FIELD,0x150D000),
                          (VALID,1),(GOLD,750)):
            c.put(STATE_VA+off,value)
        scope['outbound'].clear()
        scope['open_menu']()
        key=scope['KEY']
        self.assertEqual(c.call(0x413220,npc+0x3F7C,
                                [2,0,0,c.get(player+0x48),c.get(npc+0x48)]),0)
        self.assertEqual(scope['seen'][-1],key)
        scope['deliver'](key,'void main(){DoBuy();}')
        self.assertEqual(scope['outbound'],[
            struct.pack('<II',0x32C,c.get(npc+0x48))])
        self.assertEqual(c.get(STATE_VA+PHASE),1)
        fetches=list(scope['seen'])
        c.call(0x44B720)
        self.assertEqual(c.call(0x413220,npc+0x3F7C,
                                [2,0,0,c.get(player+0x48),c.get(npc+0x48)]),1)
        self.assertEqual(scope['seen'],fetches)
        self.assertEqual(len(scope['outbound']),1)


class ClientShopTcpTests(unittest.TestCase):
    def test_patched_32c_and_221_commit_once_over_loopback(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'native-shop-tcp.sqlite3'
            store=CharacterStore(path)
            character=store.claim_grant(store.create(0,'ShopTCP',APPEARANCE)['id'])
            with store.connect() as db:
                db.execute('UPDATE characters SET gold=750 WHERE id=?',(character['id'],))
                db.execute('UPDATE items SET quantity=2 WHERE owner_id=? AND definition_id=191',
                           (character['id'],))
            from test_named_npcs import place_for_npc
            character=place_for_npc(store,character['id'],'K07/pharmacist')
            kelly=next(row['wire_id'] for row in store.ensure_npcs(character['id'],'K07')
                       if row['npc_key']=='K07/pharmacist')
            server=create_server(port=0,logger=lambda _:None,save_path=path,
                                 native_dialogue=True,native_shop=True)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                assignment=receive_wire(sock)
                session=struct.unpack_from('<I',assignment,6)[0]
                sock.sendall(LOGIN_WIRE);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21B,0)))
                receive_wire(sock);receive_wire(sock)
                sock.sendall(frame(b'#',READY))
                h=ShopHarness(build_runtime(),session)
                h.identity(character['object_id'],kelly)
                h.feed(receive_wire(sock))  # authoritative wallet after READY
                self.assertEqual(h.c.get(STATE_VA+GOLD),750)
                sock.sendall(frame(b'#',target_action(2,kelly)))
                opening=receive_wire(sock)
                self.assertIn('포션 구입'.encode('cp949'),opening)
                sock.sendall(frame(b'#',body_request('포션 구입')))
                self.assertIn(b'DoBuy();',receive_wire(sock))
                h.open()
                self.assertEqual(len(h.requests),1)
                self.assertEqual(h.requests[0],struct.pack('<II',0x32C,kelly))
                sock.sendall(frame(b'#',h.requests[0]))
                quote=receive_wire(sock)
                stock=receive_wire(sock)
                h.feed(quote);h.feed(stock)
                stock_id=h.c.get(h.c.get(BAG)+0x48)
                self.assertEqual(stock_id,h.c.get(STATE_VA+STOCK))
                h.c.put(h.ui+0x1128,2)
                h.c.put(h.ui+0x112C,0)
                h.c.put(h.ui+0x1130,stock_id)
                h.c.call(0x42C7C0,h.ui,[0,0,0,0x258])
                self.assertEqual(len(h.requests),2)
                request=h.requests[-1]
                self.assertEqual(struct.unpack_from('<I',request)[0],0x221)
                sock.sendall(frame(b'#',request)+frame(b'#',request))
                close=receive_wire(sock)
                clear=receive_wire(sock)
                receive_wire(sock)  # native menu release
                receive_wire(sock)  # player item change and completion message
                h.feed(close);h.feed(clear)
                saved=store.get(0)
                self.assertEqual(saved['gold'],700)
                self.assertEqual(next(i['quantity'] for i in saved['items']
                                      if i['definition_id']==191),4)
                with store.connect() as db:
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM trade_receipts').fetchone()[0],1)
                self.assertEqual(h.c.get(STATE_VA+GOLD),saved['gold'])
                self.assertEqual(h.c.get(BAG),0)
            finally:
                if sock is not None:sock.close()
                server.shutdown();server.server_close()


if __name__=='__main__': unittest.main()
