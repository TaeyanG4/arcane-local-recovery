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
from unicorn.x86_const import UC_X86_REG_EBP, UC_X86_REG_ESP
from arcane.world_protocol import (NATIVE_EXIT_SOURCE, batch, event, native_menu_body,
                            native_menu_open, native_script_body)

ROOT=Path(__file__).resolve().parents[1]
FIXTURE=ROOT/'inspection/sol-npc-protocol-research/dialog_fixture.py'
FIXTURE_SHA='df4318fd33f26c8e783a31f3c09a9046e1690e8cbc6dc5c81c315536fcdf2978'
PLAYER_ID=100000000
NPC_ID=50000001


class NativeDialogPatchTests(unittest.TestCase):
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
