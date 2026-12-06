"""Version 1.0.0: native map-tail execution, projection and off-screen GDI.

The map render tail and injected x86 run in Unicorn; GDI is captured. This
does not launch a game/window or claim full GUI rendering/input verification.
"""
import os
import struct
import unittest

from arcane import client_map_overlay as overlay, client_vitals_patch as vitals
from arcane.field_catalog import FieldCatalog
from arcane.field_portals import load_portals, REGISTRY
from native_codec import NativeCodec, OBJ, ARC, STACK
from test_client_vitals import build_vitals_runtime
from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX,
    UC_X86_REG_EDX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP,
    UC_X86_REG_ESP, UC_X86_REG_EIP, UC_X86_REG_EFLAGS)

APIS = {0x50e094:('SaveDC',1), 0x50e098:('RestoreDC',2),
    0x50e05c:('CreateFontA',14), 0x50e068:('SelectObject',2),
    0x50e0e4:('CreatePen',3), 0x50e038:('DeleteObject',1),
    0x50e07c:('SetBkColor',2), 0x50e078:('SetBkMode',2),
    0x50e070:('SetTextColor',2), 0x50e0b0:('TextOutA',5),
    0x50e06c:('GetStockObject',1), 0x50e088:('Rectangle',5),
    0x50e0d0:('MoveToEx',4), 0x50e0d4:('LineTo',3)}


def signed(n):
    return n if n < 0x80000000 else n-0x100000000


class MapHarness(NativeCodec):
    def __init__(self):
        self.calls, self.texts, self.lines = [], [], []
        self.destructors = 0
        self.failed = None
        self.api_handler = None
        self.api_sites = {}
        self.client_rect = None
        self.hidden = False
        super().__init__()
        data = build_vitals_runtime()
        self.uc.mem_map(vitals.CODE_VA, 2*vitals.SECTION_SIZE)
        self.uc.mem_write(vitals.CODE_VA, data[vitals.CODE_RAW:])
        self.extra_code_range = (vitals.CODE_VA, vitals.STATE_VA)
        for site,old,_ in overlay.sites():
            self.uc.mem_write(site,data[site-0x400000:site-0x400000+len(old)])
        self.uc.mem_map(0x1600000, 0x1000)
        self.uc.mem_write(0x1600000, b'\xc3'*0x1000)
        for i, (iat, api) in enumerate(APIS.items()):
            address = 0x1600000 + 16*i
            self.put(iat, address)
            self.api_sites[address] = api

    def code(self, uc, address, size, unused):
        # Map window management stops at the OS/window boundary. The original
        # open routine and its button dispatcher still run in full.
        if address == 0x49c310:
            self.ret(28,1);return
        if address == 0x49d9c0:
            sp=uc.reg_read(UC_X86_REG_ESP)
            self.client_rect=tuple(self.get(sp+4+i*4) for i in range(4))
            self.ret(16,1);return
        if address == 0x49de90:
            self.ret(8,1);return
        if address == 0x49d8c0:
            self.hidden=True;self.ret(4,1);return
        if address == 0x4ed129:
            self.destructors += 1
            self.ret(0)
            return
        if address in self.api_sites:
            name, count = self.api_sites[address]
            sp = uc.reg_read(UC_X86_REG_ESP)
            args = [self.get(sp+4+i*4) for i in range(count)]
            if name == 'TextOutA':
                text = bytes(uc.mem_read(args[3],args[4])).decode('cp949')
                self.texts.append((signed(args[1]),signed(args[2]),text))
            if name == 'MoveToEx': self.move = tuple(map(signed,args[1:3]))
            if name == 'LineTo': self.lines.append((self.move, tuple(map(signed,args[1:3]))))
            self.calls.append((name,args))
            result = {'CreateFontA':123,'CreatePen':124}.get(name,1)
            if name == self.failed: result = 0
            if self.api_handler is not None:
                result = self.api_handler(name,args,self)
            uc.reg_write(UC_X86_REG_ECX,0xdead)
            uc.reg_write(UC_X86_REG_EDX,0xbeef)
            self.ret(count*4,result)
            return
        super().code(uc,address,size,unused)

    def render(self, key='OLD', *, world=False, origin=(250,58), hdc=77):
        self.calls.clear(); self.texts.clear(); self.lines.clear()
        sp = STACK+0xf0000
        self.put(sp+0x40,OBJ)
        self.put(sp+0xf0,OBJ+0x1000)
        self.put(OBJ+0x1008,hdc)
        self.put(OBJ+0xa8,0 if world else 1)
        self.put(0x58cce4,ARC)
        self.put(ARC+0x4dc,ARC+0x1000)
        self.uc.mem_write(ARC+0x1000,key.encode('ascii')+b'\0')
        self.put(sp+0x28,origin[0]);self.put(sp+0x30,origin[1])
        regs = (UC_X86_REG_EBX,UC_X86_REG_ECX,UC_X86_REG_EDX,
                UC_X86_REG_ESI,UC_X86_REG_EDI,UC_X86_REG_EBP)
        expected = {r:0x110+i*8 for i,r in enumerate(regs)}
        for r,v in expected.items():self.uc.reg_write(r,v)
        self.uc.reg_write(UC_X86_REG_EFLAGS,0x246)
        self.uc.reg_write(UC_X86_REG_ESP,sp)
        self.uc.emu_start(overlay.SITE,overlay.SITE+5,count=100000)
        assert self.uc.reg_read(UC_X86_REG_EIP)==overlay.SITE+5
        assert self.uc.reg_read(UC_X86_REG_ESP)==sp
        assert all(self.uc.reg_read(r)==v for r,v in expected.items())
        assert self.uc.reg_read(UC_X86_REG_EFLAGS)==0x246
        assert self.uc.reg_read(UC_X86_REG_EAX)==0
        return self.texts


class MapOverlayTests(unittest.TestCase):
    def test_original_map_open_size_toggle_and_close_dispatch(self):
        h=MapHarness()
        h.call(0x4a4ac0,OBJ,[0])
        self.assertEqual(h.client_rect,(0,0,800,416))
        h.put(OBJ+0xa8,0);h.put(OBJ+0xb4,0)
        h.call(0x4a4c10,OBJ,[1001,0])
        self.assertEqual(h.get(OBJ+0xa8),1)
        h.call(0x4a4c10,OBJ,[1001,0])
        self.assertEqual(h.get(OBJ+0xa8),0)
        h.call(0x4a4c10,OBJ,[1002,0])
        self.assertTrue(h.hidden)

    def test_original_map_mode_accepts_nd2_without_changing_field_flags(self):
        h=MapHarness()
        for site,old,_ in overlay.sites()[1:]:
            for kind in (0,1,2,4,8,16,18,16385):
                h.put(ARC+0x568,kind)
                h.uc.reg_write(UC_X86_REG_EAX,ARC)
                h.uc.reg_write(UC_X86_REG_EBP,ARC)
                h.uc.reg_write(UC_X86_REG_ESP,STACK+0xf0000)
                h.uc.emu_start(site,site+len(old),count=30)
                self.assertEqual(h.uc.reg_read(UC_X86_REG_EAX),2 if kind==18 else kind)
                self.assertEqual(h.get(ARC+0x568),kind)

    def test_original_projection_at_all_portal_endpoints(self):
        c = NativeCodec()
        c.put(0x58ccc0,OBJ)
        sp = STACK+0xf0000
        c.uc.reg_write(UC_X86_REG_EBX,ARC)
        portals = load_portals(FieldCatalog())  # verifies original body hashes
        points = [(0,0),(8159,8159),(4080,4080)]
        for rows in portals.values():
            for row in rows:
                l,t,r,b=row.rectangle
                points.extend([((l+r)//2,(t+b)//2), row.point[:2]])
        for x,y in points:
            c.put(OBJ+4,x); c.put(OBJ+8,y)
            c.uc.reg_write(UC_X86_REG_ESP,sp)
            c.uc.emu_start(0x4a40dd,0x4a4141,count=100)
            self.assertEqual((c.get(sp+0x10),c.get(sp+0x14)),
                             (overlay.project(x),overlay.project(y)))

    def test_all_regions_exact_directed_connections_and_labels(self):
        h=MapHarness()
        for key, rows in load_portals(FieldCatalog()).items():
            if not rows: continue
            h.render(key+'.fld')
            expected=[]
            for row in rows:
                if row.destination!=key:continue
                l,t,r,b=row.rectangle
                expected.append(((250+overlay.project((l+r)//2),58+overlay.project((t+b)//2)),
                    (250+overlay.project(row.point[0]),58+overlay.project(row.point[1]))))
            self.assertCountEqual(h.lines,expected)
            self.assertEqual(sum(' -> ' in t for _,_,t in h.texts),len(rows))
            self.assertTrue(all(0<=x<800 and 0<=y<400 for x,y,_ in h.texts))
            self.assertEqual([n for n,_ in h.calls].count('RestoreDC'),1)
            self.assertEqual([args[0] for n,args in h.calls if n=='DeleteObject'],[123,124])

    def test_world_entrances_and_no_false_prefix_or_unmapped_field(self):
        h=MapHarness(); h.render(world=True,origin=(240,48))
        names=[t for _,_,t in h.texts]
        self.assertTrue(any('A14 -> OLD' in t for t in names))
        self.assertTrue(any('L11 -> ND2' in t for t in names))
        self.assertEqual(len(h.lines),0)
        for key in ('OLDX','OLD.fldx','K01','','olds'):
            self.assertEqual(h.render(key),[])
            self.assertEqual(h.calls,[])
        self.assertTrue(h.render('oLd.FLD'))
        self.assertEqual(h.render(hdc=0),[])

    def test_gdi_failures_restore_state_and_release_created_handles(self):
        for name,deleted in [('SaveDC',[]),('CreateFontA',[]),('CreatePen',[123]),
                             ('GetStockObject',[123,124])]:
            h=MapHarness();h.failed=name;h.render()
            self.assertEqual(h.texts,[])
            self.assertEqual([a[0] for n,a in h.calls if n=='DeleteObject'],deleted)
            self.assertEqual(sum(n=='RestoreDC' for n,_ in h.calls),int(name!='SaveDC'))

    @unittest.skipUnless(os.name=='nt','off-screen Windows GDI verification')
    def test_real_offscreen_gdi_text_bounds_resources_and_state(self):
        from pathlib import Path
        canvas=GdiCanvas()
        try:
            h=MapHarness();h.api_handler=canvas.call
            target=os.environ.get('ARCANE_MAP_PREVIEW_DIR')
            for key in overlay.commands():
                canvas.clear()
                h.render(key or 'K07',world=not key,
                         origin=(250,58) if key else (240,48))
                self.assertFalse(canvas.live_objects)
                self.assertTrue(canvas.rects)
                self.assertTrue(all(0<=x and 0<=y and x+w<=800 and y+height<=416
                                    for x,y,w,height in canvas.rects),key)
                self.assertEqual(canvas.gdi.GetTextColor(canvas.dc),0x123456)
                if target and key in ('old','a14','nd2',''):
                    canvas.save(Path(target)/(key or 'world'))
        finally:
            canvas.close()


class GdiCanvas:
    """A memory bitmap/DC only. No windows, desktop capture or input calls."""
    def __init__(self):
        import ctypes as c
        self.c=c;self.gdi=c.WinDLL('gdi32',use_last_error=True)
        p=c.c_void_p;i=c.c_int;u=c.c_uint32;s=c.c_char_p
        signatures={'CreateCompatibleDC':(p,[p]),'CreateDIBSection':(p,[p,p,u,p,p,u]),
            'SelectObject':(p,[p,p]),'DeleteObject':(i,[p]),'DeleteDC':(i,[p]),
            'SaveDC':(i,[p]),'RestoreDC':(i,[p,i]),'CreatePen':(p,[i,i,u]),
            'GetStockObject':(p,[i]),'Rectangle':(i,[p,i,i,i,i]),
            'CreateFontA':(p,[i]*5+[u]*8+[s]),'SetBkColor':(u,[p,u]),
            'SetTextColor':(u,[p,u]),'SetBkMode':(i,[p,i]),'GetTextColor':(u,[p]),
            'TextOutA':(i,[p,i,i,s,i]),'MoveToEx':(i,[p,i,i,p]),'LineTo':(i,[p,i,i]),
            'GetTextExtentPoint32A':(i,[p,s,i,p]),'GdiFlush':(i,[])}
        for name,(result,args) in signatures.items():
            f=getattr(self.gdi,name);f.restype=result;f.argtypes=args
        self.dc=self.gdi.CreateCompatibleDC(None)
        header=struct.pack('<IiiHHIIiiII',40,800,-416,1,32,0,800*416*4,0,0,0,0)
        info=c.create_string_buffer(header+bytes(16));bits=c.c_void_p()
        self.bitmap=self.gdi.CreateDIBSection(self.dc,info,0,c.byref(bits),None,0)
        assert self.dc and self.bitmap and bits.value
        self.bits=bits.value;self.old=self.gdi.SelectObject(self.dc,self.bitmap)
        self.gdi.SetTextColor(self.dc,0x123456)
        self.live_objects=set();self.rects=[]

    def clear(self):
        self.gdi.GdiFlush();self.rects.clear()
        # Contrast stress background, not a fabricated in-game terrain image.
        row=b''.join(bytes((v,v,v,0)) for x in range(800)
                     for v in [42 if x//20%2 else 65])
        self.c.memmove(self.bits,row*416,800*416*4)

    def call(self,name,args,h):
        values=list(args)
        if name not in ('CreateFontA','CreatePen','DeleteObject','GetStockObject'):values[0]=self.dc
        if name=='CreateFontA':
            values[:5]=map(signed,values[:5])
            values[-1]=bytes(h.uc.mem_read(values[-1],5)).split(b'\0')[0]
        elif name=='TextOutA':
            values[1:3]=map(signed,values[1:3])
            values[3]=bytes(h.uc.mem_read(values[3],values[4]))
            size=(self.c.c_long*2)()
            assert self.gdi.GetTextExtentPoint32A(self.dc,values[3],values[4],size)
            self.rects.append((values[1],values[2],size[0],size[1]))
        elif name in ('MoveToEx','LineTo'):
            values[1:3]=map(signed,values[1:3])
        result=getattr(self.gdi,name)(*values)
        assert result, (name,self.c.get_last_error())
        if name in ('CreateFontA','CreatePen'):
            # GDI handles are 32-bit values, sign-extended by 64-bit ctypes.
            result &= 0xffffffff
            self.live_objects.add(result)
        if name=='DeleteObject':self.live_objects.remove(args[0])
        return result

    def save(self,path):
        from PIL import Image
        self.gdi.GdiFlush()
        raw=self.c.string_at(self.bits,800*416*4)
        Image.frombytes('RGB',(800,416),raw,'raw','BGRX').save(path.with_suffix('.png'))

    def close(self):
        self.gdi.SelectObject(self.dc,self.old)
        self.gdi.DeleteObject(self.bitmap);self.gdi.DeleteDC(self.dc)


if __name__=='__main__':
    unittest.main()
