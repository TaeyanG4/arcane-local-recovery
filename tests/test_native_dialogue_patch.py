"""Run the production native dialog guard bytes in isolated original x86 code."""
import hashlib
import contextlib
import io
import runpy
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from arcane.arcane_protocol import cstring, frame
from arcane.character_store import CharacterStore
from arcane.client_dialog_patch import verify_dialog_patch
from arcane.client_arrival_patch import verify_arrival_patch
from arcane.client_input_patch import verify_input_patch
from arcane.local_probe import create_server
import native_codec  # Adds the bundled Unicorn runtime to this isolated test.
from test_local_login import LOGIN_WIRE, receive_wire
from test_local_world import APPEARANCE, target_action
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EBP, UC_X86_REG_ESP, UC_X86_REG_ECX
from test_client_input import InputFixture
from arcane.world_protocol import (NATIVE_EXIT_SOURCE, batch, event, native_menu_body,
                            native_menu_open, native_script_body)

ROOT=Path(__file__).resolve().parents[1]
FIXTURE=ROOT/'inspection/sol-npc-protocol-research/dialog_fixture.py'
FIXTURE_SHA='df4318fd33f26c8e783a31f3c09a9046e1690e8cbc6dc5c81c315536fcdf2978'
PLAYER_ID=100000000
NPC_ID=50000001


class DialogueInputFixture:
    """Parent DOWN/UP through native UI gates and menu selection.

    Frozen script/GDI setup is reused with explicit sender overrides. The
    original MFC message map runs; Win32 rectangle/capture calls are modeled.
    No physical GUI or wrapper is run.
    Original 226, 242 and 383 senders execute; memory-file/archive plumbing
    and the socket sink are isolated boundaries. No packet is hand-injected
    on behalf of the mouse selection.
    """
    def __init__(self,field_top=0,player_id=PLAYER_ID,npc_id=NPC_ID,open_menu=True,
                 native_mfc=True,completion_ack=True):
        source=FIXTURE.read_bytes()
        if hashlib.sha256(source).hexdigest()!=FIXTURE_SHA:
            raise ValueError('Frozen dialogue fixture changed')
        original_argv=sys.argv
        try:
            sys.argv=['dialog_fixture','--native-row','--cp949-key','--dispatcher']
            self.scope={'__name__':'__isolated_dialog_input__'}
            setup=source.decode('utf-8').split('\nkey_bytes=',1)[0]
            # Remove exactly the frozen fixture's *mock fetch registration*.
            # Keep the file unchanged and run the real sender below instead.
            fetch_hook='c.uc.hook_add(UC_HOOK_CODE,fetch,begin=0x446c60,end=0x446c60)\n'
            if setup.count(fetch_hook)!=1:raise ValueError('Unknown fetch boundary')
            if completion_ack:
                ack_stub='elif a==0x447390:c.ret(0)'
                if setup.count(ack_stub)!=1:raise ValueError('Unknown completion boundary')
                setup=setup.replace(ack_stub,'elif a==0x447390:pass')
            with contextlib.chdir(ROOT):
                exec(setup.replace(fetch_hook,''),self.scope)
        finally:
            sys.argv=original_argv
        c=self.c=self.scope['c']
        self.player=self.scope['PLAYER']; self.ui=self.scope['UI']
        c.uc.mem_map(0x1700000,0x10000); c.extra_code_range=(0x1700000,0x1701000)
        self.input=InputFixture(codec=c,api_base=0x1700000,scratch=0x1702000,
                                native_buttons=True,native_chat=True,native_mfc=native_mfc)
        c.put(native_codec.OBJ,0x512c50)  # Audited CFieldWnd vtable/message map.
        runtime=(ROOT/'runtime/ArcaneLocal.exe').read_bytes()
        verify_input_patch(runtime);verify_dialog_patch(runtime)
        for offset,size in ((0x10dc00,66),(0x10dd00,137),
                            (0x37737,5),(0x37781,4),(0x37790,5)):
            c.uc.mem_write(0x400000+offset,runtime[offset:offset+size])
        c.put(0x58ccc0,self.player);c.put(self.player+0x3cb0,npc_id)
        c.put(self.player+0x48,player_id);c.put(self.scope['NPC']+0x48,npc_id)
        if npc_id!=NPC_ID:c.call(0x4c2b00,0x58dd1c,[self.scope['NPC']])
        c.put(0x533510,player_id);c.put(self.player+0x66,100,2)
        # Ordinary player, with the original world constructor's active state.
        # 0x4c would bypass the normal-player world-state guard.
        c.put(self.player+0x4584,0,1);c.put(0x583dcc,0xffffffff)
        c.put(0x58cce4,0x1703000)
        c.put(self.scope['ARC']+0xbc,field_top)
        self.field_top=field_top
        view=self.scope['VIEW'];c.put(self.player+0x34,view)
        c.put(self.player+4,300);c.put(self.player+8,100);c.put(self.player+0xc,0)
        c.put(view+0x190,0);c.put(view+0x194,0)
        for address,cleanup in ((0x48c0c0,0),(0x42a010,4)):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args,n=cleanup:c.ret(n),
                          begin=address,end=address)

        def signed(value):return value if value<0x80000000 else value-0x100000000

        def setrect(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4)
            for i in range(4):c.put(ptr+i*4,c.get(sp+8+i*4))
            c.ret(20,1)

        def offset(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4)
            dx=signed(c.get(sp+8));dy=signed(c.get(sp+12))
            for i,delta in enumerate((dx,dy,dx,dy)):
                c.put(ptr+i*4,signed(c.get(ptr+i*4))+delta)
            c.ret(12,1)

        def pt(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4)
            x=signed(c.get(sp+8));y=signed(c.get(sp+12))
            left,top,right,bottom=(signed(c.get(ptr+i*4)) for i in range(4))
            c.ret(12,int(left<=x<right and top<=y<bottom))

        for i,(iat,hook) in enumerate(((0x50e624,setrect),(0x50e640,offset),(0x50e63c,pt))):
            address=0x1700100+i*0x10;c.put(iat,address)
            c.uc.hook_add(UC_HOOK_CODE,hook,begin=address,end=address)
        self.outbound=[]
        send_buffer=self.scope['BUF']+0x80000;active_archive=[None]

        def arc_ctor(u,a,s,d):
            archive=u.reg_read(UC_X86_REG_ECX);active_archive[0]=archive
            c.put(archive+0x14,0);c.put(archive+0x24,send_buffer)
            c.put(archive+0x28,send_buffer+4096);c.ret(16,archive)

        def send(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP)
            pointer,count,flag=(c.get(sp+i) for i in (4,8,12))
            if flag!=1 or not 0<count<=4096:raise AssertionError('Unexpected native send')
            self.outbound.append(bytes(u.mem_read(pointer,count)));c.ret(12,1)

        def observe_fetch(u,a,s,d):
            pointer=c.get(u.reg_read(UC_X86_REG_ESP)+4)
            self.scope['seen'].append(bytes(u.mem_read(pointer,64)).split(b'\0')[0].decode('cp949'))

        def observe_cstring(u,a,s,d):
            field=u.reg_read(UC_X86_REG_ECX)+8;pointer=c.get(field)
            # NativeCodec models CArchive CString output from this dictionary;
            # populate it from the actual constructed request's CString.
            c.strings[field-native_codec.OBJ]=bytes(u.mem_read(pointer,64)).split(b'\0')[0].decode('cp949')

        hooks=((0x4f5f59,lambda *args:c.ret(4)),(0x4f51a7,arc_ctor),
               (0x4f530b,lambda *args:c.ret(0)),
               (0x4edb98,lambda *args:c.ret(0,c.get(active_archive[0]+0x24)-send_buffer)),
               (0x4f5fe1,lambda *args:c.ret(0,send_buffer)),(0x432900,send),
               (0x446c60,observe_fetch),(0x4525e0,observe_cstring))
        for address,hook in hooks:
            c.uc.hook_add(UC_HOOK_CODE,hook,begin=address,end=address)
        for address in (0x4d84b4,0x4f5283,0x4f5ff3):
            c.uc.hook_add(UC_HOOK_CODE,lambda *args:c.ret(0),begin=address,end=address)
        if open_menu:self.dispatch(native_menu_open(player_id,npc_id,'임무 수락'))

    def dispatch(self,wire):
        c=self.c;arc=self.scope['ARC'];buf=self.scope['BUF'];payload=wire[9:]
        c.uc.mem_write(buf,payload)
        c.put(arc+0x14,1);c.put(arc+0x24,buf);c.put(arc+0x28,buf+len(payload))
        c.call(0x437350,0x58cc88,[arc,0x1203])
        if c.get(arc+0x24)!=buf+len(payload):
            raise AssertionError('Native dispatcher did not consume the complete body')

    def click(self,x=180,y=190):
        self.input.message(0x201,x,y+self.field_top,flags=1)
        self.input.message(0x202,x,y+self.field_top)


class NativeDialogPatchTests(unittest.TestCase):
    def test_real_mfc_message_map_and_script_completion_sender(self):
        f=DialogueInputFixture(native_mfc=True,completion_ack=True)
        self.assertEqual([struct.unpack_from('<I',p)[0] for p in f.outbound],[0x226,0x23a])
        f.outbound.clear();f.click()
        self.assertEqual(f.outbound,[struct.pack('<IB',0x226,0)+cstring('임무 수락')])

    def test_field_creation_reenable_reproduces_scaled_menu_miss(self):
        for enable in (True,False):
            with self.subTest(enable_after_create=enable):
                f=DialogueInputFixture();c=f.c;calls=[]
                def enable_window(u,a,s,d):
                    sp=u.reg_read(UC_X86_REG_ESP)
                    calls.append((c.get(sp+4),bool(c.get(sp+8))))
                    c.ret(8,0)
                api=0x1700150;c.put(0x50e604,api)
                c.uc.hook_add(UC_HOOK_CODE,enable_window,begin=api,end=api)
                # Run the real post-Create code, including MFC EnableWindow.
                # Stop at its continuation before the enclosing SEH epilogue.
                c.uc.mem_write(0x4c10cc,bytes([int(enable)]))
                c.uc.hook_add(UC_HOOK_CODE,
                    lambda u,a,s,d:u.reg_write(native_codec.UC_X86_REG_EIP,native_codec.STOP),
                    begin=0x4c10d2,end=0x4c10d2)
                c.call(0x4c10c5)
                self.assertEqual(calls,[(0x8888,enable)])
                f.outbound.clear()
                if enable:
                    # Windows routes to the enabled child. Its LPARAM remains
                    # physical; the wrapper scales only the parent HWND path.
                    point=288|(304<<16)  # 1280x960 physical point for180,190.
                    c.call(0x4efc37,native_codec.OBJ,[0x201,1,point])
                    c.call(0x4efc37,native_codec.OBJ,[0x202,0,point])
                    self.assertEqual(f.outbound,[])
                else:
                    f.click()
                    self.assertEqual(f.outbound,[struct.pack('<IB',0x226,0)+cstring('임무 수락')])

    def test_native_front_control_and_world_state_gate_menu_clicks(self):
        f=DialogueInputFixture();c=f.c
        # An actual native visible-control rectangle blocks the field handler.
        root=0x1704000;control=0x1704100;array=0x1704200
        c.put(0x5833dc,root);c.put(0x5833cc,array);c.put(array,control)
        c.put(0x5833d0,1);c.put(control+0x10,root);c.put(control+0x2c,1)
        for i,value in enumerate((150,170,210,210)):c.put(control+0x68+i*4,value)
        f.click();self.assertEqual(f.scope['seen'],['#init'])
        c.put(control+0x2c,0)
        for state in (0,2):
            c.put(0x583dcc,state)
            f.click();self.assertEqual(f.scope['seen'],['#init'])
        c.put(0x583dcc,0xffffffff)
        f.click();self.assertEqual(f.scope['seen'],['#init','임무 수락'])

    def test_parent_mouse_down_up_selects_original_quest_menu(self):
        for field_top in (0,24):
            with self.subTest(field_top=field_top):
                f=DialogueInputFixture(field_top)
                self.assertEqual(f.scope['seen'],['#init'])
                self.assertEqual(f.c.get(0x58173c),0)
                f.click()
                self.assertEqual(f.scope['seen'],['#init','임무 수락'])
                self.assertEqual(f.outbound[-1],struct.pack('<IB',0x226,0)+cstring('임무 수락'))
                self.assertEqual([row[1] for row in f.input.dispatched],[0x201,0x202])
                self.assertEqual(f.c.get(0x58173c),1)
                # The request lock prevents duplicate fetches before a response.
                f.click()
                self.assertEqual(f.scope['seen'],['#init','임무 수락'])
                f.dispatch(native_menu_body(PLAYER_ID,NPC_ID,'임무 수락',token=(123456789,987654321)))
                self.assertEqual(f.outbound[-3:],[struct.pack('<III',0x242,123456789,987654321),
                                                struct.pack('<I',0x383),struct.pack('<IB',0x23a,0)])
                self.assertEqual(f.c.get(f.player+0x3fa8),0)

    def test_production_body_uses_original_setevent_242_then_exit_383(self):
        runtime=(ROOT/'runtime/ArcaneLocal.exe').read_bytes()
        verify_dialog_patch(runtime)
        verify_arrival_patch(runtime,require_fingerprint=True)
        original_argv=sys.argv
        try:
            with contextlib.chdir(ROOT),contextlib.redirect_stdout(io.StringIO()):
                scope=runpy.run_path(str(ROOT/'inspection/astra-native-economy/setevent_probe.py'))
        finally:
            sys.argv=original_argv
        c=scope['c'];arc=scope['ARC'];buf=scope['BUF']
        for offset,size in ((0x10dc00,66),(0x10dd00,137),
                            (0x37737,5),(0x37781,4),(0x37790,5)):
            self.assertEqual(bytes(c.uc.mem_read(0x400000+offset,size)),
                             runtime[offset:offset+size])

        def dispatch(wire):
            payload=wire[9:]
            c.uc.mem_write(buf,payload)
            c.put(arc+0x14,1);c.put(arc+0x24,buf);c.put(arc+0x28,buf+len(payload))
            c.call(0x437350,0x58cc88,[arc,0x1203])
            self.assertEqual(c.get(arc+0x24),buf+len(payload))

        dispatch(native_menu_open(PLAYER_ID,NPC_ID,'임무 수락'))
        self.assertEqual(c.get(scope['PLAYER']+0x3fa8),1)
        self.assertEqual(c.call(0x413220,scope['NPC']+0x3f7c,
                                [2,0,0,PLAYER_ID,NPC_ID]),0)
        token=(123456789,987654321)
        scope['order'].clear()
        dispatch(native_menu_body(PLAYER_ID,NPC_ID,'임무 수락',token=token))
        expected=struct.pack('<III',0x242,*token)
        self.assertEqual(scope['outbound'][-1],expected)
        self.assertEqual(scope['order'],[('wire',expected.hex()),('exit383',)])
        self.assertEqual(c.get(scope['PLAYER']+0x3fa8),0)

    def test_original_setevent_wire_commits_once_over_loopback(self):
        with tempfile.TemporaryDirectory() as folder:
            store=CharacterStore(Path(folder)/'native-x86-tcp.sqlite3')
            character=store.create(0,'NativeBridge',APPEARANCE)
            character=store.claim_grant(character['id'])
            npc_id=next(row['wire_id'] for row in store.ensure_npcs(
                character['id'],'K07') if row['npc_key']=='K07/instructor')
            logs=[];server=create_server(port=0,logger=logs.append,save_path=store.path,
                                         native_dialogue=True)
            sock=None
            try:
                sock=socket.create_connection(server.server_address,timeout=3)
                receive_wire(sock)
                sock.sendall(LOGIN_WIRE);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IB',0x21b,0)))
                receive_wire(sock);receive_wire(sock)
                sock.sendall(frame(b'#',struct.pack('<IH',0x370,0xffff)))
                sock.sendall(frame(b'#',target_action(2,npc_id)))
                opening=receive_wire(sock)
                self.assertIn(struct.pack('<IB',npc_id,0x2a),opening)

                original_argv=sys.argv
                try:
                    with contextlib.chdir(ROOT),contextlib.redirect_stdout(io.StringIO()):
                        scope=runpy.run_path(str(ROOT/'inspection/astra-native-economy/setevent_probe.py'))
                finally:
                    sys.argv=original_argv
                c=scope['c'];arc=scope['ARC'];buf=scope['BUF']
                c.put(scope['PLAYER']+0x48,character['object_id'])
                c.put(scope['PLAYER']+0x3cb0,npc_id)
                c.put(0x533510,character['object_id'])
                c.put(scope['NPC']+0x48,npc_id)
                c.call(0x4c2b00,0x58dd1c,[scope['NPC']])
                runtime=(ROOT/'runtime/ArcaneLocal.exe').read_bytes()
                verify_dialog_patch(runtime)
                verify_arrival_patch(runtime,require_fingerprint=True)
                for offset,size in ((0x10dc00,66),(0x10dd00,137),
                                    (0x37737,5),(0x37781,4),(0x37790,5)):
                    c.uc.mem_write(0x400000+offset,runtime[offset:offset+size])

                def dispatch(wire):
                    payload=wire[9:]
                    c.uc.mem_write(buf,payload)
                    c.put(arc+0x14,1);c.put(arc+0x24,buf);c.put(arc+0x28,buf+len(payload))
                    c.call(0x437350,0x58cc88,[arc,0x1203])
                    self.assertEqual(c.get(arc+0x24),buf+len(payload))

                dispatch(opening)
                self.assertEqual(c.get(scope['PLAYER']+0x3fa8),1)
                self.assertEqual(c.call(0x413220,scope['NPC']+0x3f7c,
                                        [2,0,0,character['object_id'],npc_id]),0)
                sock.sendall(frame(b'#',struct.pack('<IB',0x226,0)+cstring('임무 수락')))
                body=receive_wire(sock)
                revision=store.get(0)['revision']
                self.assertIsNone(store.quest_status(character['id'])[0])
                scope['order'].clear()
                dispatch(body)
                self.assertEqual(scope['order'],[
                    ('wire',scope['outbound'][-1].hex()),('exit383',)])
                self.assertEqual(struct.unpack_from('<I',scope['outbound'][-1])[0],0x242)
                sock.sendall(frame(b'#',scope['outbound'][-1])+
                             frame(b'#',struct.pack('<I',0x383)))
                receive_wire(sock)
                self.assertEqual(store.quest_status(character['id'])[0]['state'],'active')
                self.assertEqual(store.get(0)['revision'],revision+1)
                sock.sendall(frame(b'#',target_action(2,npc_id)))
                reopened=receive_wire(sock)
                self.assertIn('임무 납품'.encode('cp949'),reopened)
            finally:
                if sock is not None: sock.close()
                server.shutdown();server.server_close()

    def test_runtime_guard_consumes_and_releases_original_native_bodies(self):
        source=FIXTURE.read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(),FIXTURE_SHA)
        original_argv=sys.argv
        try:
            sys.argv=['dialog_fixture','--native-row','--cp949-key','--dispatcher',
                      '--input','--script-exit']
            scope={'__name__':'__isolated_dialog_fixture__'}
            code=source.decode('utf-8').split('\nkey_bytes=',1)[0]
            with contextlib.chdir(ROOT): exec(code,scope)
        finally:
            sys.argv=original_argv
        c=scope['c'];npc=scope['NPC'];player=scope['PLAYER'];ui=scope['UI']
        arc=scope['ARC'];buf=scope['BUF']
        runtime=(ROOT/'runtime/ArcaneLocal.exe').read_bytes()
        verify_input_patch(runtime)
        verify_dialog_patch(runtime)
        verify_arrival_patch(runtime,require_fingerprint=True)
        for offset,size in ((0x10dc00,66),(0x10dd00,137),
                            (0x37737,5),(0x37781,4),(0x37790,5)):
            c.uc.mem_write(0x400000+offset,runtime[offset:offset+size])
        c.put(player+0x3cb0,NPC_ID)
        c.put(0x533510,PLAYER_ID)
        allocated=[];deleted=[];exits=[]
        c.uc.hook_add(UC_HOOK_CODE,
                      lambda u,a,s,d:allocated.append(c.get(u.reg_read(UC_X86_REG_EBP)+12)),
                      begin=0x4524df,end=0x4524df)
        c.uc.hook_add(UC_HOOK_CODE,
                      lambda u,a,s,d:deleted.append(c.get(u.reg_read(UC_X86_REG_ESP))),
                      begin=0x4ece93,end=0x4ece93)
        c.uc.hook_add(UC_HOOK_CODE,
                      lambda u,a,s,d:(exits.append(1),c.ret(0)),
                      begin=0x445db0,end=0x445db0)

        def dispatch(wire):
            self.assertEqual(struct.unpack_from('<I',wire,5)[0],0x1203)
            payload=wire[9:]
            c.uc.mem_write(buf,payload)
            c.put(arc+0x14,1);c.put(arc+0x24,buf);c.put(arc+0x28,buf+len(payload))
            c.call(0x437350,0x58cc88,[arc,0x1203])
            self.assertEqual(c.get(arc+0x24),buf+len(payload))

        def deliver(kind,payload,target=NPC_ID):
            dispatch(batch(PLAYER_ID,[event(target,kind,payload)]))

        opening=native_menu_open(PLAYER_ID,NPC_ID,'임무 수락')
        dispatch(opening)
        self.assertEqual((c.get(player+0x3fa8),c.get(ui+0x1c0)),(1,2))
        self.assertEqual(scope['seen'],['#init'])
        view=scope['VIEW']
        c.put(player+0x34,view)
        c.put(player+4,300);c.put(player+8,100);c.put(player+0xc,0)
        c.put(view+0x190,0);c.put(view+0x194,0)

        def signed(value):
            return value if value<0x80000000 else value-0x100000000

        def setrect(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4)
            for i in range(4): c.put(ptr+i*4,c.get(sp+8+i*4))
            c.ret(20,1)

        def offset(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4)
            dx=signed(c.get(sp+8));dy=signed(c.get(sp+12))
            for i,delta in enumerate((dx,dy,dx,dy)):
                c.put(ptr+i*4,signed(c.get(ptr+i*4))+delta)
            c.ret(12,1)

        def pt(u,a,s,d):
            sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4)
            x=signed(c.get(sp+8));y=signed(c.get(sp+12))
            left,top,right,bottom=(signed(c.get(ptr+i*4)) for i in range(4))
            c.ret(12,int(left<=x<right and top<=y<bottom))

        for iat,target,hook in ((0x50e624,0x50df50,setrect),
                                (0x50e640,0x50df60,offset),
                                (0x50e63c,0x50df70,pt)):
            c.put(iat,target)
            c.uc.hook_add(UC_HOOK_CODE,hook,begin=target,end=target)
        self.assertNotEqual(c.call(0x48bef0,ui,[player,180,190]),0xffffffff)
        self.assertEqual(c.call(0x48bef0,ui,[player,20,20]),0xffffffff)
        first_rows=tuple(c.get(ui+0x30+4*i) for i in range(2))
        dispatch(opening)
        self.assertEqual((c.get(player+0x3fa8),c.get(ui+0x1c0)),(1,2))
        self.assertEqual(first_rows,tuple(c.get(ui+0x30+4*i) for i in range(2)))

        init='void main(){AddKey("임무 수락");AddKey("닫기");}'
        deliver(0x2b,native_script_body('#init',init))
        self.assertEqual((c.get(player+0x3fa8),c.get(ui+0x1c0)),(1,2))
        missing='void main(){AddKey("임무 수락");}'
        raw=missing.encode('cp949')+b'\0'
        unknown=cstring('미등록 과거 키')+struct.pack('<I',len(raw))+b'\x03'+raw
        deliver(0x2b,unknown)
        deliver(0x2b,native_script_body('#init',init),target=59999999)
        other=npc+0x10000
        c.uc.mem_write(other,bytes(c.uc.mem_read(npc,0x4a20)))
        c.put(other+0x48,NPC_ID+1)
        c.call(0x4c2b00,0x58dd1c,[other])
        deliver(0x2b,native_script_body('#init',init),target=NPC_ID+1)
        self.assertEqual((c.get(player+0x3fa8),c.get(ui+0x1c0)),(1,2))
        c.put(0x58ccc0,0)
        deliver(0x2b,native_script_body('닫기',NATIVE_EXIT_SOURCE))
        c.put(0x58ccc0,player)
        c.put(player+0x3cb0,NPC_ID+1)
        deliver(0x2b,native_script_body('닫기',NATIVE_EXIT_SOURCE))
        c.put(player+0x3cb0,NPC_ID)
        c.put(player+0x3fa8,0)
        deliver(0x2b,native_script_body('닫기',NATIVE_EXIT_SOURCE))
        c.put(player+0x3fa8,1)
        self.assertEqual((c.get(player+0x3fa8),c.get(ui+0x1c0)),(1,2))

        dispatch(native_menu_body(PLAYER_ID,NPC_ID,'임무 수락'))
        self.assertEqual(c.get(player+0x3fa8),0)
        self.assertEqual(len(exits),1)
        before=c.get(ui+0x1c0)
        deliver(0x2b,native_script_body('#init',init))
        self.assertEqual(c.get(ui+0x1c0),before)
        dispatch(opening)
        self.assertEqual((c.get(player+0x3fa8),c.get(ui+0x1c0)),(1,2))
        self.assertNotEqual(first_rows,tuple(c.get(ui+0x30+4*i) for i in range(2)))
        c.put(player+0x3fa8,2)
        deliver(0x2b,native_script_body('닫기',NATIVE_EXIT_SOURCE))
        self.assertEqual(c.get(ui+0x1c0),2)
        c.call(0x412d50,npc+0x3f7c)
        self.assertEqual(len(allocated),len(set(allocated)))
        self.assertTrue(all(deleted.count(pointer)==1 for pointer in allocated),
                        (len(allocated),len(deleted),
                         [(hex(pointer),deleted.count(pointer)) for pointer in allocated]))


if __name__=='__main__': unittest.main(verbosity=2)
