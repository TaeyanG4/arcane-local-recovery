"""Input regression fixtures execute the patched x86 in isolated Unicorn memory.

No game process, native window, physical mouse input or saved characters are used.
MFC/Win32 boundaries are stubbed; original parent dispatch and button-release
handlers run. cnc-ddraw scaling is a documented boundary, not a GUI simulation.
"""
import struct
import unittest

from arcane.client_input_patch import apply_input_patch, input_code, verify_input_patch
from native_codec import NativeCodec, OBJ, ARC, BUF, STOP, ROOT
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_ECX, UC_X86_REG_EIP, UC_X86_REG_ESP

MAIN_HWND=0x7777
FIELD_HWND=0x8888


def patched_image():
    data=bytearray((ROOT/'inspection/extracted/Program_Executable_Files/Main.exe').read_bytes())
    edits=[]
    def patch(offset,old,new,reason):
        if data[offset:offset+len(old)]!=old:raise ValueError(hex(offset))
        assert len(old)==len(new)
        data[offset:offset+len(old)]=new; edits.append((offset,new))
    apply_input_patch(data,patch)
    return data,edits


class InputFixture:
    def __init__(self,native_release=False,native_field_poll=False,native_tick=False,native_buttons=False,
                 *,codec=None,api_base=0x50df00,scratch=BUF+0x100,native_chat=False,native_mfc=False):
        self.c=codec if codec is not None else NativeCodec(); c=self.c
        _,edits=patched_image()
        for offset,value in edits:c.uc.mem_write(0x400000+offset,value)
        _,self.labels=input_code()
        self.dispatched=[]; self.ticks=[]; self.visible=True
        self.capture=0; self.active=MAIN_HWND; self.keys={1:0,2:0}; self.released=0
        c.put(0x58ccc4,OBJ); c.put(0x582cd8,MAIN_HWND); c.put(OBJ+0x1c,FIELD_HWND)
        c.put(0x5847fc,scratch); c.put(scratch,scratch+0x100)
        c.put(scratch+0x174,api_base+0xe0)
        c.put(0x5834b4,0); c.put(0x5833d0,0); c.put(0x5833e0,0); c.put(0x58ccc0,0)
        c.put(0x583d14,BUF+0x1000)
        for i,iat in enumerate((0x50e554,0x50e574,0x50e570,0x50e4b8,0x50e544,0x50e620)):
            address=api_base+i*0x10
            c.put(iat,address)
            def api(uc,pc,size,unused,iat=iat):
                sp=uc.reg_read(UC_X86_REG_ESP)
                if iat==0x50e554:c.ret(4,int(self.visible))
                elif iat==0x50e574:
                    old=self.capture; self.capture=c.get(sp+4); c.ret(4,old)
                elif iat==0x50e570:
                    self.capture=0; self.released+=1; c.ret(0,1)
                elif iat==0x50e4b8:c.ret(0,self.capture)
                elif iat==0x50e544:c.ret(0,self.active)
                elif iat==0x50e620:c.ret(4,self.keys[c.get(sp+4)])
            c.uc.hook_add(UC_HOOK_CODE,api,begin=address,end=address)
        def dispatch(uc,pc,size,unused):
            sp=uc.reg_read(UC_X86_REG_ESP); this=uc.reg_read(UC_X86_REG_ECX)
            msg,flags,point=(c.get(sp+i) for i in (4,8,12))
            xy=struct.unpack('<hh',struct.pack('<I',point))
            self.dispatched.append((this,msg,flags,xy))
            if native_mfc:return  # Observe, then run the original message map.
            if this==OBJ and ((native_release and msg in (0x202,0x205)) or
                              (native_buttons and msg in (0x201,0x202,0x204,0x205))):
                # MFC's POINT by-value handler ABI expands LPARAM to x/y DWORDs.
                c.put(sp+4,flags); c.put(sp+8,xy[0]); c.put(sp+12,xy[1])
                uc.reg_write(UC_X86_REG_EIP,{0x201:0x4bb590,0x202:0x4bcd30,
                                               0x204:0x4bc850,0x205:0x4bcf50}[msg])
            else:c.ret(12,17)
        c.uc.hook_add(UC_HOOK_CODE,dispatch,begin=0x4efc37,end=0x4efc37)
        if not native_chat:
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(12),begin=0x425ae0,end=0x425ae0)
        c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(12),begin=api_base+0xe0,end=api_base+0xe0)
        if not native_field_poll:
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(0),begin=0x4bc8f0,end=0x4bc8f0)
        def tick(*args):
            self.ticks.append((c.get(OBJ+0xe0),c.get(OBJ+0xe4))); c.ret(0)
        if not native_tick:
            c.uc.hook_add(UC_HOOK_CODE,tick,begin=0x4b78c0,end=0x4b78c0)

    def message(self,msg,x,y,flags=0):
        packed=(x&65535)|((y&65535)<<16)
        self.c.call(0x4c1690,ARC,[msg,flags,packed])
        return self.dispatched[-1]

    def tick(self):self.c.call(self.labels['tick'],OBJ)


class ClientInputTests(unittest.TestCase):
    def test_patch_has_valid_pe_mapping_and_rejects_old_or_corrupt_client(self):
        import pefile
        data,_=patched_image(); verify_input_patch(data)
        pe=pefile.PE(data=bytes(data)); code,labels=input_code()
        for address in labels.values():
            section=pe.get_section_by_rva(address-0x400000)
            self.assertEqual(section.Name,b'.text\0\0\0')
            self.assertTrue(section.Characteristics&0x20000000)
        self.assertEqual(len(data),(ROOT/'inspection/extracted/Program_Executable_Files/Main.exe').stat().st_size)
        self.assertEqual(struct.unpack_from('<I',data,0xc10bb)[0],0x58000000)
        self.assertEqual(data[0xc10cb:0xc10cd],bytes.fromhex('6a00'))
        stale=bytearray(data);stale[0xc10cc]=1
        with self.assertRaises(ValueError):verify_input_patch(stale)
        data[0xc16dd]=0x90
        with self.assertRaises(ValueError):verify_input_patch(data)
        with self.assertRaises(ValueError):verify_input_patch((ROOT/'inspection/extracted/Program_Executable_Files/Main.exe').read_bytes())

    def test_full_field_clicks_route_after_scaling_for_all_resolutions(self):
        from arcane.display_settings import RESOLUTIONS
        f=InputFixture()
        # cnc-ddraw v7.1 uses (logical-1)/(viewport-1) when adjmouse is on.
        # This is a modeled wrapper boundary; the bridge must not scale twice.
        for width,height in RESOLUTIONS:
            for x,y in ((32,32),(400,208),(700,350),(799,415)):
                physical=(round(x*(width-1)/799),round(y*(height-1)/599))
                logical=(round(physical[0]*799/(width-1)),
                         round(physical[1]*599/(height-1)))
                for msg in (0x201,0x202,0x204,0x205):
                    self.assertEqual(f.message(msg,*logical),(OBJ,msg,0,(x,y)))

    def test_hud_keyboard_hidden_and_absent_field_use_original_main_dispatch(self):
        f=InputFixture()
        for msg,x,y in ((0x201,300,416),(0x204,300,500),(0x201,800,200),
                        (0x201,-1,100),(0x201,100,-1),(0x100,0,0)):
            self.assertEqual(f.message(msg,x,y)[0],ARC)
        f.visible=False; self.assertEqual(f.message(0x201,400,200)[0],ARC)
        f.visible=True; f.c.put(0x58ccc4,0)
        self.assertEqual(f.message(0x201,400,200)[0],ARC)

    def test_field_origin_and_outside_release_reach_original_native_handlers(self):
        f=InputFixture(native_release=True); f.c.put(ARC+0xbc,24)
        self.assertEqual(f.message(0x201,700,374)[3],(700,350))
        f.c.put(OBJ+0xe0,1); f.capture=MAIN_HWND
        self.assertEqual(f.message(0x202,900,800)[0],OBJ)
        self.assertEqual(f.c.get(OBJ+0xe0),0); self.assertEqual(f.capture,0)
        f.c.put(OBJ+0xe4,1); f.c.put(OBJ+0x3c,1)
        self.assertEqual(f.message(0x205,-10,-10)[0],OBJ)
        self.assertEqual(f.c.get(OBJ+0xe4),0); self.assertEqual(f.c.get(OBJ+0x3c),0)

    def test_capture_stays_on_main_and_returns_previous_owner(self):
        f=InputFixture(); f.capture=0x9999
        self.assertEqual(f.c.call(f.labels['capture'],OBJ,[FIELD_HWND]),0x9999)
        self.assertEqual(f.capture,MAIN_HWND)

    def test_original_field_down_receives_normalized_distant_point(self):
        f=InputFixture(); c=f.c
        c.put(0x58ccc0,BUF+0x4000); c.put(BUF+0x4000+0x4584,76,1)
        c.put(BUF+0x4000+0x66,100,2); c.put(0x58cce4,BUF+0x9000)
        c.put(0x5847d0,0)
        c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(0),begin=0x48c0c0,end=0x48c0c0)
        c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(4),begin=0x42a010,end=0x42a010)
        points=[]
        def field_point(uc,address,size,unused):
            sp=uc.reg_read(UC_X86_REG_ESP)
            points.append((c.get(sp+8),c.get(sp+12)))
            uc.reg_write(UC_X86_REG_EIP,STOP)
        c.uc.hook_add(UC_HOOK_CODE,field_point,begin=0x4bb4c0,end=0x4bb4c0)
        # Real field down after the tested parent bridge boundary. This is the
        # last pixel-coordinate boundary before original field/world conversion.
        c.call(0x4bb590,OBJ,[1,700,350])
        self.assertEqual(points,[(700,350)])

    def test_lost_button_up_clears_continuous_move_but_preserves_click_path(self):
        f=InputFixture(); f.c.put(OBJ+0xe0,1); f.c.put(OBJ+0xe4,1)
        f.c.put(OBJ+0x3c,1); f.capture=MAIN_HWND
        # Native player path is separate from the field's held-button state.
        f.c.put(BUF+0x3e7c,2); f.c.put(BUF+0x3d14,4608)
        f.keys={1:1,2:1}  # Low bit alone means an earlier press, not currently held.
        f.tick()
        self.assertEqual(f.ticks,[(0,0)]); self.assertEqual(f.capture,0)
        self.assertEqual(f.c.get(OBJ+0x3c),0)
        self.assertEqual((f.c.get(BUF+0x3e7c),f.c.get(BUF+0x3d14)),(2,4608))

    def test_held_buttons_remain_held_and_focus_loss_does_not_release_other_capture(self):
        f=InputFixture(); f.c.put(OBJ+0xe0,1); f.c.put(OBJ+0xe4,1)
        f.keys={1:0x8000,2:0x8000}; f.capture=MAIN_HWND; f.tick()
        self.assertEqual(f.ticks[-1],(1,1)); self.assertEqual(f.released,0)
        f.active=0; f.capture=0x9999; f.tick()
        self.assertEqual(f.ticks[-1],(0,0)); self.assertEqual(f.capture,0x9999)

    def test_original_field_poll_runs_only_while_right_button_state_is_held(self):
        f=InputFixture(native_field_poll=True); c=f.c
        cursor_polls=[]; idle=[]
        def stop_poll(uc,pc,size,unused):
            cursor_polls.append(pc); uc.reg_write(UC_X86_REG_EIP,STOP)
        def stop_idle(uc,pc,size,unused):
            idle.append(pc); uc.reg_write(UC_X86_REG_EIP,STOP)
        c.uc.hook_add(UC_HOOK_CODE,stop_poll,begin=0x430b10,end=0x430b10)
        c.uc.hook_add(UC_HOOK_CODE,stop_idle,begin=0x4bc9e0,end=0x4bc9e0)
        c.put(OBJ+0xe4,1)
        c.call(0x4bc8f0,OBJ)  # Original field poll enters cursor conversion.
        self.assertEqual(cursor_polls,[0x430b10])
        f.keys[2]=0  # A physical UP was missed by the window message route.
        f.tick()       # Patched pre-tick clears the held state.
        self.assertEqual(c.get(OBJ+0xe4),0)
        c.call(0x4bc8f0,OBJ)
        self.assertEqual(cursor_polls,[0x430b10])
        self.assertEqual(idle,[0x4bc9e0])


if __name__=='__main__':unittest.main(verbosity=2)
