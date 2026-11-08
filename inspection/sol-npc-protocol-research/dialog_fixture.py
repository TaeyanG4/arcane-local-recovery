"""Isolated original NPC script/dialog fixture; never launches game or opens saves.

Run from the project root with: python inspection/sol-npc-protocol-research/dialog_fixture.py
"""
import sys, struct
from collections import deque
sys.path.insert(0,"tools")
from native_codec import NativeCodec,OBJ,ARC,BUF,STOP
from unicorn import UC_HOOK_CODE
from unicorn.x86_const import UC_X86_REG_EIP,UC_X86_REG_ESP,UC_X86_REG_EAX,UC_X86_REG_ECX
NATIVE_ROW="--native-row" in sys.argv
CP949_KEY="--cp949-key" in sys.argv
DISPATCH="--dispatcher" in sys.argv
INPUT="--input" in sys.argv
LIFECYCLE="--lifecycle" in sys.argv
COBATCH="--co-batch" in sys.argv
NO_SWEEP="--no-sweep" in sys.argv
if LIFECYCLE and not (NATIVE_ROW and DISPATCH and "--script-exit" in sys.argv):
 raise SystemExit("--lifecycle requires --native-row --dispatcher --script-exit")
if COBATCH and not DISPATCH:raise SystemExit("--co-batch requires --dispatcher")
KEY="퀘스트 보기" if CP949_KEY else "probe"
c=NativeCodec();c.uc.mem_map(0x1500000,0x20000)
trail=deque(maxlen=30)
if NATIVE_ROW:c.uc.hook_add(UC_HOOK_CODE,lambda u,a,s,d:trail.append(a))
NPC=0x1500000;EVENT=0x1510000;PLAYER=OBJ+0x5000
c.put(0x58ccc0,PLAYER);c.put(NPC+0x48,50000001);c.put(PLAYER+0x48,100000000)
def alloc(u,a,s,d):
 p=c.heap;c.heap+=0x100;u.mem_write(p,bytes(0x100));c.ret(0,p)
def free(u,a,s,d):c.ret(4,0)
c.uc.hook_add(UC_HOOK_CODE,alloc,begin=0x4d09b7,end=0x4d09b7)
c.uc.hook_add(UC_HOOK_CODE,free,begin=0x4d0a46,end=0x4d0a46)
def imp(delta):
 def f(u,a,s,d):
  p=c.get(u.reg_read(UC_X86_REG_ESP)+4);v=(c.get(p)+delta)&0xffffffff;c.put(p,v);c.ret(4,v)
 return f
def strlen(u,a,s,d):
 p=c.get(u.reg_read(UC_X86_REG_ESP)+4);n=0
 while u.mem_read(p+n,1)!=bytes(1):n+=1
 c.ret(4,n)
def cs(u,a,s,d):c.ret(4)
for iat,target,fn in [(0x50e2f0,0x50df00,imp(1)),(0x50e2ec,0x50df10,imp(-1)),(0x50e28c,0x50df20,strlen),(0x50e34c,0x50df30,cs),(0x50e348,0x50df40,cs)]:
 c.put(iat,target);c.uc.hook_add(UC_HOOK_CODE,fn,begin=target,end=target)
seen=[]
def fetch(u,a,s,d):
 p=c.get(u.reg_read(UC_X86_REG_ESP)+4);seen.append(bytes(u.mem_read(p,64)).split(bytes(1))[0].decode("cp949"));c.ret(4)
c.uc.hook_add(UC_HOOK_CODE,fetch,begin=0x446c60,end=0x446c60)
def read(ctor,reader,target,wire):
 c.call(ctor,target)
 c.uc.mem_write(BUF,wire);c.put(ARC+0x14,1);c.put(ARC+0x24,BUF+1);c.put(ARC+0x28,BUF+len(wire))
 c.call(reader,target,[ARC]);assert c.get(ARC+0x24)==BUF+len(wire)
from pathlib import Path
from world_protocol import batch,event
c.put(NPC,0x5101e0);c.put(NPC+0x20,61,2);c.put(NPC+0x22,61,2)
c.uc.mem_write(BUF+0x10000,Path("inspection/creatures.bin").read_bytes())
c.put(0x58cd4c,BUF+0x10000);c.put(0x58d55c,300)
c.put(0x58cd28+0x8f0+0x18,OBJ+0x8000)
c.put(OBJ+0x8000+4*61,OBJ+0x9000)
c.put(OBJ+0x9004,OBJ+0x9100);c.put(OBJ+0x9100,OBJ+0x9200);c.put(OBJ+0x9208,6)
assert c.call(0x4cc3f0,0x58cd28,[61])==6
c.put(0x58cca8,1);c.put(0x58dd20,OBJ+0xa000);c.put(0x58dd24,17)
c.put(0x58dd28,0);c.put(0x58dd2c,OBJ+0xb000)
for i in range(16):c.put(OBJ+0xb000+i*16,OBJ+0xb010+i*16 if i<15 else 0)
c.call(0x4c2b00,0x58dd1c,[NPC])
c.call(0x415c30)
UI=0x583138;ROW=EVENT+0x4000;VIEW=EVENT+0x5000
c.put(UI+0x1c0,1);c.put(UI+0x30,ROW);c.put(ROW,NPC)
c.put(ROW+0x58,1);c.put(ROW+0x5c,1);c.put(ROW+0x60,1);c.put(NPC+0x34,VIEW)
if NATIVE_ROW:
 c.put(UI+0x1c0,0);c.put(UI+0x30,0)
 c.uc.mem_map(0x1530000,0x100000)
 def extent(u,a,s,d):
  sp=u.reg_read(UC_X86_REG_ESP);n=c.get(sp+12);size=c.get(sp+16)
  c.put(size,n*8);c.put(size+4,16);c.ret(16,1)
 def compatible_dc(u,a,s,d):c.ret(4,0x700)
 def select_object(u,a,s,d):c.ret(8,0)
 def set_bk_mode(u,a,s,d):c.ret(8,1)
 def set_text_color(u,a,s,d):c.ret(8,0)
 drawn=[]
 def text_out(u,a,s,d):
  sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+16);n=c.get(sp+20)
  drawn.append(bytes(u.mem_read(ptr,n)));c.ret(20,1)
 def create_dib(u,a,s,d):
  out=c.get(u.reg_read(UC_X86_REG_ESP)+16)
  c.put(out,0x1530000);c.ret(24,0x800)
 def copy_rect(u,a,s,d):
  sp=u.reg_read(UC_X86_REG_ESP);dst=c.get(sp+4);src=c.get(sp+8)
  u.mem_write(dst,bytes(u.mem_read(src,16)));c.ret(8,1)
 tls={}
 def tls_alloc(u,a,s,d):c.ret(0,0)
 def tls_get(u,a,s,d):
  key=c.get(u.reg_read(UC_X86_REG_ESP)+4);c.ret(4,tls.get(key,0))
 def tls_set(u,a,s,d):
  sp=u.reg_read(UC_X86_REG_ESP);tls[c.get(sp+4)]=c.get(sp+8);c.ret(8,1)
 def init_cs(u,a,s,d):c.ret(4)
 alloc_sizes={}
 def global_alloc(u,a,s,d):
  sp=u.reg_read(UC_X86_REG_ESP);n=c.get(sp+8);p=c.heap
  c.heap+=(n+15)&~15;u.mem_write(p,bytes(n));alloc_sizes[p]=n;c.ret(8,p)
 def local_realloc(u,a,s,d):
  sp=u.reg_read(UC_X86_REG_ESP);old=c.get(sp+4);n=c.get(sp+8);p=c.heap
  c.heap+=(n+15)&~15;u.mem_write(p,bytes(n))
  if old:u.mem_write(p,bytes(u.mem_read(old,min(alloc_sizes.get(old,0),n))))
  alloc_sizes[p]=n;c.ret(12,p)
 def global_lock(u,a,s,d):
  p=c.get(u.reg_read(UC_X86_REG_ESP)+4);c.ret(4,p)
 def get_version(u,a,s,d):c.ret(0,4)
 def time_now(u,a,s,d):c.ret(0,0)
 def delete_dc(u,a,s,d):c.ret(4,1)
 for iat,target,fn in ((0x50e0ac,0x50df80,extent),(0x50e12c,0x50df90,compatible_dc),
                       (0x50e068,0x50de00,select_object),
                       (0x50e078,0x50de10,set_bk_mode),
                       (0x50e070,0x50de40,set_text_color),
                       (0x50e0b0,0x50de50,text_out),
                       (0x50e04c,0x50de20,create_dib),
                       (0x50e644,0x50de30,copy_rect),
                       (0x50e1c8,0x50dfa0,tls_alloc),(0x50e354,0x50dfb0,init_cs),
                       (0x50e298,0x50dfc0,global_alloc),(0x50e1c4,0x50dfe8,global_alloc),
                       (0x50e1d8,0x50dfac,local_realloc),
                       (0x50e360,0x50dfd0,global_lock),
                       (0x50e1dc,0x50dfe0,tls_get),(0x50e1d4,0x50dff0,tls_set),
                       (0x50e19c,0x50dff8,get_version)):
  c.put(iat,target);c.uc.hook_add(UC_HOOK_CODE,fn,begin=target,end=target)
 c.put(0x50e68c,0x50de60);c.uc.hook_add(UC_HOOK_CODE,time_now,begin=0x50de60,end=0x50de60)
 c.put(0x50e090,0x50de70);c.uc.hook_add(UC_HOOK_CODE,delete_dc,begin=0x50de70,end=0x50de70)
 c.put(0x50e038,0x50df59);c.uc.hook_add(UC_HOOK_CODE,lambda u,a,s,d:c.ret(4,1),begin=0x50df59,end=0x50df59)
hits=[];texts=[]
def boundary(u,a,s,d):
 if a==0x413250:
  hits.append("layout")
  if not NATIVE_ROW:c.ret(8)
 elif a==0x447390:c.ret(0)
 elif a==0x4edf4c:c.ret(0,EVENT+0x8000)
 elif a==0x48ad50:
  hits.append("insert")
  if not NATIVE_ROW:c.ret(32,EVENT+0x3000)
 elif a==0x41ca20:
  if not NATIVE_ROW:c.ret(0)
def watch(u,a,s,d):
 hits.append(hex(a))
 if a==0x46b060:
  sp=u.reg_read(UC_X86_REG_ESP);texts.append(("Say",u.reg_read(UC_X86_REG_ECX),bytes(u.mem_read(c.get(sp+4),3))))
 if a==0x48bcd0:
  sp=u.reg_read(UC_X86_REG_ESP);texts.append(("Dialog",c.get(sp+4),bytes(u.mem_read(c.get(sp+8),3))))
for a in (0x413250,0x447390,0x4edf4c,0x48ad50,0x41ca20):c.uc.hook_add(UC_HOOK_CODE,boundary,begin=a,end=a)
for a in (0x48bf60,0x48bf10,0x46b060,0x48bcd0):c.uc.hook_add(UC_HOOK_CODE,watch,begin=a,end=a)
if DISPATCH:c.uc.hook_add(UC_HOOK_CODE,lambda u,a,s,d:c.ret(0),begin=0x460e00,end=0x460e00)
def dispatch_many(events):
 wire=batch(100000000,[event(50000001,kind,payload) for kind,payload in events])[9:]
 c.uc.mem_write(BUF,wire);c.put(ARC+0x14,1);c.put(ARC+0x24,BUF);c.put(ARC+0x28,BUF+len(wire))
 c.call(0x437350,0x58cc88,[ARC,0x1203]);assert c.get(ARC+0x24)==BUF+len(wire)
def dispatch_payload(kind,payload):dispatch_many([(kind,payload)])
key_bytes=KEY.encode("cp949")
wire=bytes.fromhex("2a02000523696e6974")+bytes([len(key_bytes)])+key_bytes
init_body='void main(){AddKey("퀘스트 보기");}' if CP949_KEY else "void main(){AddKey(probe);}"
if COBATCH:
 raw=init_body.encode("cp949")+bytes(1)
 body_payload=bytes([5])+b"#init"+struct.pack("<I",len(raw))+bytes([3])+raw
 dispatch_many([(0x2a,wire[1:]),(0x2b,body_payload)])
elif DISPATCH:dispatch_payload(0x2a,wire[1:])
else:
 read(0x452220,0x4522f0,OBJ,wire)
 c.call(0x448aa0,0x58cc88,[OBJ,NPC])
assert seen==["#init"] and c.get(PLAYER+0x3fa8)==1
assert c.get(NPC+0x3f88)==2
def body_event(body,at,key="#init"):
 raw=body.encode("cp949")+bytes(1)
 key_raw=key.encode("cp949")
 wire=bytes([0x2b,len(key_raw)])+key_raw+struct.pack("<I",len(raw))+bytes([3])+raw
 if DISPATCH:dispatch_payload(0x2b,wire[1:])
 else:
  read(0x452330,0x4523d0,at,wire)
  c.call(0x448b80,0x58cc88,[at,NPC])
try:
 if not COBATCH:body_event(init_body,EVENT)
except Exception as e:
 if NATIVE_ROW:print("native-row-failure",type(e).__name__,str(e),hex(c.uc.reg_read(UC_X86_REG_EIP)),hits,[hex(x) for x in trail])
 raise
rects=[]
def signed(v):return v if v<0x80000000 else v-0x100000000
def rect(ptr):return tuple(signed(c.get(ptr+i*4)) for i in range(4))
def setrect(u,a,s,d):
 sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4)
 for i in range(4):c.put(ptr+i*4,c.get(sp+8+i*4))
 c.ret(20,1)
def offset(u,a,s,d):
 sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4);dx=signed(c.get(sp+8));dy=signed(c.get(sp+12))
 for i,delta in enumerate((dx,dy,dx,dy)):c.put(ptr+i*4,signed(c.get(ptr+i*4))+delta)
 c.ret(12,1)
def pt(u,a,s,d):
 sp=u.reg_read(UC_X86_REG_ESP);ptr=c.get(sp+4);x=signed(c.get(sp+8));y=signed(c.get(sp+12))
 left,top,right,bottom=rect(ptr);rects.append((left,top,right,bottom))
 c.ret(12,int(left<=x<right and top<=y<bottom))
for iat,target,fn in ((0x50e624,0x50df50,setrect),(0x50e640,0x50df60,offset),(0x50e63c,0x50df70,pt)):
 c.put(iat,target);c.uc.hook_add(UC_HOOK_CODE,fn,begin=target,end=target)
if NATIVE_ROW:
 row=c.get(UI+0x30)
 c.put(PLAYER+0x34,VIEW)
 c.put(PLAYER+4,300);c.put(PLAYER+8,100);c.put(PLAYER+0xc,0)
 c.put(VIEW+0x190,0);c.put(VIEW+0x194,0)
 assert c.get(UI+0x1c0)==1 and c.get(row)==PLAYER
 assert (c.get(row+0x58),c.get(row+0x5c),c.get(row+0x60))==(1,1,0)
 assert drawn==[key_bytes]*3
 assert c.call(0x48bf60,UI,[NPC])==0 and c.call(0x48bf60,UI,[PLAYER])==1
 print("native-row",hits,"count",c.get(UI+0x1c0),"row",hex(row),
       "fields",[hex(c.get(row+j)) for j in (0,0x44,0x48,0x58,0x5c,0x60)],
       "owner-match",c.call(0x48bf60,UI,[NPC]),c.call(0x48bf60,UI,[PLAYER]),
       "drawn",drawn)
 try:
  idx=c.call(0x48bef0,UI,[PLAYER,180,190]);assert idx==1
  inside=rects[-1]
  assert c.call(0x48bef0,UI,[PLAYER,20,20])==0xffffffff
  print("native-hit",inside,"inside",idx,"outside",hex(c.call(0x48bef0,UI,[PLAYER,20,20])))
  if INPUT:
   c.put(PLAYER+0x3cb0,50000001);c.put(PLAYER+0x4584,0x4c,1);c.put(0x58cce4,1)
   for addr,cleanup,value in ((0x49dd10,8,0),(0x49dda0,0,0),(0x430e40,4,1),(0x4bcfd0,0,1)):
    c.uc.hook_add(UC_HOOK_CODE,lambda u,a,s,d,n=cleanup,v=value:c.ret(n,v),begin=addr,end=addr)
   c.put(0x50e570,0x50df58)
   c.uc.hook_add(UC_HOOK_CODE,lambda u,a,s,d:c.ret(0,1),begin=0x50df58,end=0x50df58)
   handler=EVENT+0x9000
   before=len(seen);c.call(0x4bcd30,handler,[0,20,20]);assert len(seen)==before
   c.call(0x4bcd30,handler,[0,180,190]);chosen=0
  else:chosen=c.call(0x413220,NPC+0x3f7c,[idx,0,0,100000000,50000001])
  assert chosen==0 and seen==["#init",KEY]
  assert c.call(0x48bef0,UI,[PLAYER,180,190])==0xffffffff
  assert c.call(0x413220,NPC+0x3f7c,[idx,0,0,100000000,50000001])==0
  assert seen==["#init",KEY]
  c.call(0x44b720)
  assert c.call(0x48bef0,UI,[PLAYER,180,190])==idx
  assert c.call(0x413220,NPC+0x3f7c,[idx,0,0,100000000,50000001])==0
  assert seen==["#init",KEY,KEY]
  request=NativeCodec().player(strings={8:KEY},address=0x4525e0)
  assert request==struct.pack("<I",0x226)+bytes([0,len(key_bytes)])+key_bytes
  print("native-select",idx,"chosen",chosen,"request",request.hex(),"counter",c.get(PLAYER+0x3fa8))
  p=c.get(NPC+0x3f84);entry=c.get(p+4)
  body_event("void main(){RemoveAllKey();}",EVENT+0x100)
  assert c.get(entry+8)==0 and c.get(PLAYER+0x3fa8)==1
  assert int.from_bytes(c.uc.mem_read(row+0x41,1),"little")==1
  print("native-remove-all","key-enabled",c.get(entry+8),"counter",c.get(PLAYER+0x3fa8),"row-removed",int.from_bytes(c.uc.mem_read(row+0x41,1),"little"))
  c.put(0x533510,100000000);c.put(PLAYER+0x3cb0,50000001);c.put(NPC+0x3fa8,1);c.put(0x5847d0,4)
  if "--script-exit" in sys.argv:
   exit_wire=NativeCodec().player(values={4:0x383},address=0x44b9b0)
   assert exit_wire==bytes.fromhex("83030000")
   exit_send=[]
   def outbound_exit(u,a,s,d):exit_send.append(u.reg_read(UC_X86_REG_ECX));c.ret(0)
   c.uc.hook_add(UC_HOOK_CODE,outbound_exit,begin=0x445db0,end=0x445db0)
   body_event("void main(){Exit();}",EVENT+0x200)
   assert exit_send==[0x58cc88]
   print("native-exit-wire",exit_wire.hex(),"outbound-calls",len(exit_send))
  else:c.call(0x485090,PLAYER)
  assert c.get(PLAYER+0x3fa8)==0 and c.get(NPC+0x3fa8)==0 and c.get(0x5847d0)==0
  print("native-close","counter",c.get(PLAYER+0x3fa8),"npc-counter",c.get(NPC+0x3fa8),"row-removed",int.from_bytes(c.uc.mem_read(row+0x41,1),"little"))
  if LIFECYCLE:
   if NO_SWEEP:
    dispatch_payload(0x2a,wire[1:]);body_event(init_body,EVENT+0x300)
    assert c.get(UI+0x1c0)==2 and c.get(UI+0x30)==row and c.get(UI+0x34)!=row
    print("native-unswept-reopen","count",c.get(UI+0x1c0),"old-removed",int.from_bytes(c.uc.mem_read(row+0x41,1),"little"))
    sys.exit(0)
   c.call(0x48ac70,UI)
   print("native-sweep","count",c.get(UI+0x1c0))
   assert c.get(UI+0x1c0)==0
   dispatch_payload(0x2a,wire[1:])
   assert c.get(PLAYER+0x3fa8)==1 and seen[-1]=="#init"
   body_event('void main(){AddKey("퀘스트 보기");}' if CP949_KEY else "void main(){AddKey(probe);}",EVENT+0x300)
   assert c.get(UI+0x1c0)==1
   reopened=c.get(UI+0x30);assert reopened!=row and c.get(reopened)==PLAYER
   if c.get(0x58173c)==1:
    assert c.call(0x48bef0,UI,[PLAYER,180,190])==0xffffffff
    c.call(0x44b720)
   assert c.call(0x48bef0,UI,[PLAYER,180,190])==1
   print("native-reopen","counter",c.get(PLAYER+0x3fa8),"count",c.get(UI+0x1c0),"suppression",c.get(0x58173c))
   before=len(seen);c.call(0x413220,NPC+0x3f7c,[1,0,0,100000000,50000001]);assert seen[before:]==[KEY]
   body_event("void main(){Exit();}",EVENT+0x400)
   assert c.get(PLAYER+0x3fa8)==0
   c.call(0x48ac70,UI);assert c.get(UI+0x1c0)==0
   before=len(seen)
   body_event('void main(){AddKey("퀘스트 보기");}' if CP949_KEY else "void main(){AddKey(probe);}",EVENT+0x500,KEY)
   assert c.get(PLAYER+0x3fa8)==0 and c.get(UI+0x1c0)==1 and len(seen)==before
   late=c.get(UI+0x30);assert c.get(late)==PLAYER and int.from_bytes(c.uc.mem_read(late+0x41,1),"little")==0
   if INPUT:
    c.call(0x4bcd30,handler,[0,180,190]);assert len(seen)==before
   print("native-late-body","counter",c.get(PLAYER+0x3fa8),"count",c.get(UI+0x1c0),"requests",len(seen)-before)
   body_event("void main(){Exit();}",EVENT+0x600,KEY)
   c.call(0x48ac70,UI);assert c.get(UI+0x1c0)==0 and c.get(PLAYER+0x3fa8)==0
   assert len(exit_send)==2
   print("native-late-exit","counter",c.get(PLAYER+0x3fa8),"count",c.get(UI+0x1c0),"outbound-calls",len(exit_send))
 except Exception as e:
  print("native-probe-failure",type(e).__name__,str(e),hex(c.uc.reg_read(UC_X86_REG_EIP)),[hex(x) for x in trail]);raise
 sys.exit(0)
p=c.get(NPC+0x3f84);init=c.get(p);probe=c.get(p+4)
assert c.get(probe+8)==1 and c.get(ROW+0x5c)==0
assert "layout" in hits and "0x48bf60" in hits and "0x48bf10" in hits
c.put(NPC+4,300);c.put(NPC+8,100);c.put(NPC+0xc,0)
for j,v in ((0x44,0xffffffe8),(0x48,0xfffffff0),(0x4c,48),(0x50,22)):c.put(ROW+j,v)
c.put(VIEW+0x190,0);c.put(VIEW+0x194,0)
c.put(ROW+0x5c,1)
idx=c.call(0x48bef0,UI,[PLAYER,180,190])
assert idx==1
assert c.call(0x48bef0,UI,[PLAYER,20,20])==0xffffffff
def choose():return c.call(0x413220,NPC+0x3f7c,[idx,0,0,100000000,50000001])
assert choose()==0 and seen==["#init","probe"] and c.get(0x58173c)==1
assert c.call(0x48bef0,UI,[PLAYER,180,190])==0xffffffff
assert choose()==0 and seen==["#init","probe"]
c.call(0x44b720)
assert choose()==0 and seen==["#init","probe","probe"]
wire=NativeCodec().player(strings={8:"probe"},address=0x4525e0)
assert wire.hex()=="26020000000570726f6265"
c.put(init+8,1);c.put(probe+8,1)
body_event("void main(){RemoveAllKey();}",EVENT+0x100)
assert c.get(init+8)==1 and c.get(probe+8)==0
body_event("void main(){Say(50000001,"+chr(34)+"Hi"+chr(34)+");}",EVENT+0x200)
assert ("Say",NPC,b"Hi"+bytes(1)) in texts
assert ("Dialog",NPC,b"Hi"+bytes(1)) in texts
assert "insert" in hits
c.put(PLAYER+0x3fa8,0)
read(0x452220,0x4522f0,OBJ+0x3000,bytes.fromhex("2a0000"))
c.call(0x448aa0,0x58cc88,[OBJ+0x3000,NPC])
assert c.get(NPC+0x3f88)==0 and seen[-1]=="#init" and c.get(PLAYER+0x3fa8)==1
print("PASS native 2a/2b, AddKey/RemoveAllKey/Say, UI/select/fetch/61, empty 2a")
