"""Version 1.0.0. Isolated Astra SetEvent selection proof; no game, real save, or production writes.
Run from repository root: python inspection/astra-native-economy/setevent_probe.py
Reuses the frozen receiving-guard appendix and registered dialog fixture instead of copying their implementations.
"""
import hashlib,struct
from pathlib import Path

FROZEN = {
    'docs/astra-native-dialogue-design.md': '8c271620fbd3c80574b05cacd4b1f5f927ef3da48daa6081520faf67eeed7702',
    'inspection/sol-npc-protocol-research/dialog_fixture.py': 'df4318fd33f26c8e783a31f3c09a9046e1690e8cbc6dc5c81c315536fcdf2978',
}
for name,digest in FROZEN.items():
    assert hashlib.sha256(Path(name).read_bytes()).hexdigest()==digest,(name,'fixture changed')
document=Path('docs/astra-native-dialogue-design.md').read_text(encoding='utf-8')
guard=document.split('```python\n',1)[1].split('\n```',1)[0]
exec(guard[:guard.index('\nexit_sends=[]')])
rows=[]
def cstring(pointer):
    return bytes(c.uc.mem_read(pointer,256)).split(b'\0',1)[0].decode('cp949')
for address in range(0x52ba50,0x52c6bc,12):
    name,fn,description=struct.unpack('<III',c.uc.mem_read(address,12))
    rows.append((address,cstring(name),fn,cstring(description)))
assert len(rows)==265
assert next(row for row in rows if row[1]=='SetEvent')[:3]==(0x52be64,'SetEvent',0x4182a0)
assert c.get(0x52c6bc)==0
print('PASS builtin registration table: 265 entries, SetEvent at52be64 ->4182a0, sentinel52c6bc')
exit_sends=[]
c.uc.hook_add(UC_HOOK_CODE,lambda u,ad,s,d:(exit_sends.append(1),order.append(('exit383',)),c.ret(0)),begin=0x445db0,end=0x445db0)
# Original SetEvent sender executes; only generic in-memory file/archive and socket are fixture boundaries.
send_buffer=BUF+0x80000
outbound=[];order=[];active_archive=[None];sender_args=[]
def mem_ctor(u,a,s,d):c.ret(4)
def arc_ctor(u,a,s,d):
 archive=u.reg_read(UC_X86_REG_ECX);active_archive[0]=archive
 c.put(archive+0x14,0);c.put(archive+0x24,send_buffer);c.put(archive+0x28,send_buffer+4096)
 c.ret(16,archive)
def flush(u,a,s,d):c.ret(0)
def length(u,a,s,d):c.ret(0,c.get(active_archive[0]+0x24)-send_buffer)
def detach(u,a,s,d):c.ret(0,send_buffer)
def send(u,a,s,d):
 sp=u.reg_read(UC_X86_REG_ESP);p,n,flag=(c.get(sp+i) for i in (4,8,12))
 raw=bytes(u.mem_read(p,n));outbound.append(raw);order.append(('wire',raw.hex()))
 assert flag==1;c.ret(12,1)
def record_sender(u,a,s,d):
 sp=u.reg_read(UC_X86_REG_ESP);sender_args.append((c.get(sp+4),c.get(sp+8)))
for addr,fn in ((0x4f5f59,mem_ctor),(0x4f51a7,arc_ctor),(0x4f530b,flush),(0x4edb98,length),(0x4f5fe1,detach),(0x432900,send)):
 c.uc.hook_add(UC_HOOK_CODE,fn,begin=addr,end=addr)
for addr in (0x4d84b4,0x4f5283,0x4f5ff3):
 c.uc.hook_add(UC_HOOK_CODE,lambda u,a,s,d:c.ret(0),begin=addr,end=addr)
c.uc.hook_add(UC_HOOK_CODE,record_sender,begin=0x447b40,end=0x447b40)
# First selected body uses SetEvent without Exit to expose cached reexecution.
open_menu()
snapshot_before=(c.get(PLAYER+0x3fa8),c.get(0x58dca0),c.get(0x58dca4))
assert c.call(0x413220,NPC+0x3f7c,[2,0,0,100000000,50000001])==0
fetches=list(seen)
deliver(KEY,'void main(){SetEvent(2147483647,2147483646);}')
expected=struct.pack('<III',0x242,2147483647,2147483646)
assert outbound==[expected] and sender_args==[(2147483647,2147483646)]
assert (c.get(PLAYER+0x3fa8),c.get(0x58dca0),c.get(0x58dca4))==snapshot_before
c.call(0x44b720)
assert c.call(0x413220,NPC+0x3f7c,[2,0,0,100000000,50000001])==1
assert outbound==[expected,expected] and seen==fetches
print('PASS original selected script -> SetEvent4182a0 -> sender447b40 -> socket432900',
      expected.hex(),'twice; cached return1, no new226; positive31-bit args exact')
deliver(KEY,'void main(){SetEvent(999,888);}')
assert outbound==[expected,expected]
print('PASS duplicate received body rejected; cached body not overwritten or executed')
deliver('#close','void main(){Exit();}')
assert len(exit_sends)==1 and c.get(PLAYER+0x3fa8)==0
before_close=len(outbound)
deliver(KEY,'void main(){SetEvent(999,888);}')
assert len(outbound)==before_close
print('PASS closed late body produces no callback')
open_menu()
assert c.call(0x413220,NPC+0x3f7c,[2,0,0,100000000,50000001])==0
order.clear()
deliver(KEY,'void main(){SetEvent(123456789,987654321);Exit();}')
assert outbound[-1]==struct.pack('<III',0x242,123456789,987654321)
assert order==[('wire',outbound[-1].hex()),('exit383',)]
assert len(exit_sends)==2 and c.get(PLAYER+0x3fa8)==0
print('PASS reopened selected body SetEvent before Exit383; counter0; order',order)
print('NOTE generic CMemFile/CArchive allocator and socket boundaries are fixtures; no real TCP/DB or GUI')
