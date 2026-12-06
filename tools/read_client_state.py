"""Version 1.6.0: distinguish actor definition from motion in read-only state.

--dialogue prints bounded input/menu fields without dumping player data or saves.
--inventory prints bounded item locations/held flags without reading saves.
--combat prints bounded original action/selection/resource fields.
The legacy no-argument preview probe remains available for restoration work.
"""
import argparse
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import struct
import time
from datetime import datetime, timezone
ROOT=Path(__file__).resolve().parents[1]
k=c.WinDLL('kernel32',use_last_error=True)
k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]; k.OpenProcess.restype=w.HANDLE
k.ReadProcessMemory.argtypes=[w.HANDLE,c.c_void_p,c.c_void_p,c.c_size_t,c.POINTER(c.c_size_t)]; k.ReadProcessMemory.restype=w.BOOL
k.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,c.POINTER(w.DWORD)]; k.QueryFullProcessImageNameW.restype=w.BOOL
k.CloseHandle.argtypes=[w.HANDLE]
class ClientMemory:
 def __init__(self,manifest=None):
  expected=(ROOT/'runtime/ArcaneLocal.exe').resolve()
  if manifest is None:
   process=json.loads((ROOT/'logs/client-process.json').read_text())
  else:
   manifest=Path(manifest).resolve()
   if not manifest.is_relative_to((ROOT/'runs').resolve()):raise ValueError('Test manifest must be under runs/')
   process=json.loads(manifest.read_text())
   expected=(manifest.parent/'runtime/ArcaneLocal.exe').resolve()
   if Path(process['exe']).resolve()!=expected or process.get('actual_saves_used') is not False:
    raise ValueError('Not an isolated playtest manifest')
   if process.get('ended'):raise ValueError('Test session has ended')
  pid=process['pid']
  self.handle=k.OpenProcess(0x1010,False,pid)
  if not self.handle: raise OSError(c.get_last_error(),'Game is not running')
  buf=c.create_unicode_buffer(32768); n=w.DWORD(len(buf))
  if not k.QueryFullProcessImageNameW(self.handle,0,buf,c.byref(n)): raise OSError(c.get_last_error())
  if Path(buf.value).resolve()!=expected: raise ValueError('Unexpected process path')
 def read(self,addr,size):
  buf=c.create_string_buffer(size); done=c.c_size_t()
  if not k.ReadProcessMemory(self.handle,addr,buf,size,c.byref(done)): raise OSError(c.get_last_error(),hex(addr))
  return buf.raw[:done.value]
 def dword(self,addr): return struct.unpack('<I',self.read(addr,4))[0]
 def close(self): k.CloseHandle(self.handle)

def dialogue_snapshot(m):
 """Read fixed UI fields only; the process can change between individual reads."""
 player=m.dword(0x58ccc0);field=m.dword(0x58ccc4)
 row_count=m.dword(0x583138+0x1c0);control_count=m.dword(0x5833d0)
 if row_count>64 or control_count>128:raise ValueError('UI count outside diagnostic bound')
 def rect(address):return list(struct.unpack('<4i',m.read(address,16)))
 rows=[]
 for i in range(row_count):
  row=m.dword(0x583138+0x30+i*4)
  if not row:continue
  owner=m.dword(row)
  rows.append(dict(key_index=m.dword(row+0x58),enabled=m.dword(row+0x5c),
                   removed=m.read(row+0x41,1)[0],owner_is_player=owner==player,
                   local_xywh=rect(row+0x44)))
 controls=[];array=m.dword(0x5833cc);root=m.dword(0x5833dc)
 for i in range(control_count):
  ptr=m.dword(array+i*4)
  if ptr and m.dword(ptr+0x2c):
   controls.append(dict(index=i,is_root=ptr==root,rect=rect(ptr+0x68),
                        flags=m.dword(ptr+0x48)))
 active=m.dword(0x5833e0)
 keys=[];target=m.dword(player+0x3cb0) if player else 0
 buckets=m.dword(0x58dd20);bucket_count=m.dword(0x58dd24)
 npc=0
 if buckets and 0<bucket_count<=1000003:
  node=m.dword(buckets+((target>>4)%bucket_count)*4)
  for _ in range(128):
   if not node:break
   if m.dword(node+8)==target:npc=m.dword(node+12);break
   node=m.dword(node)
 if npc:
  table=m.dword(npc+0x3f84);count=m.dword(npc+0x3f88)
  if count>64:raise ValueError('Menu key count outside diagnostic bound')
  for i in range(count):
   entry=m.dword(table+4*i);key=m.dword(entry)
   text=m.read(key,64).split(b'\0')[0].decode('cp949',errors='replace')
   keys.append(dict(index=i,key=text,body_cached=bool(m.dword(entry+4)),
                    enabled=m.dword(entry+8)))
 field_enabled=None;field_style=None
 if field:
  user=c.WinDLL('user32',use_last_error=True)
  user.IsWindowEnabled.argtypes=[w.HWND];user.IsWindowEnabled.restype=w.BOOL
  user.GetWindowLongW.argtypes=[w.HWND,c.c_int];user.GetWindowLongW.restype=w.LONG
  hwnd=m.dword(field+0x1c)
  field_enabled=bool(user.IsWindowEnabled(hwnd))
  field_style=hex(user.GetWindowLongW(hwnd,-16)&0xffffffff)
 return dict(dialogue_count=m.dword(player+0x3fa8) if player else None,
             field_enabled=field_enabled,field_style=field_style,
             target=m.dword(player+0x3cb0) if player else None,
             hp=struct.unpack('<H',m.read(player+0x66,2))[0] if player else None,
             role=m.read(player+0x4584,1)[0] if player else None,
             world_state=m.dword(0x583dcc),suppression=m.dword(0x58173c),
             buttons=[m.dword(field+i) for i in (0xe0,0xe4,0x1e0)] if field else None,
             modal=bool(active and m.dword(active+0x48)&0x800000),
             main_prefilter=bool(m.dword(0x5834b4)),rows=rows,keys=keys,
             target_registered=bool(npc),
             visible_controls=controls)

def inventory_snapshot(m):
 """Read known item/container fields only; this is a non-atomic observation."""
 player=m.dword(0x58ccc0);ui=m.dword(0x58cc84)
 def item(ptr):
  if not ptr:return None
  return dict(pointer=hex(ptr),wire_id=m.dword(ptr+0x48),
              definition=struct.unpack('<H',m.read(ptr+0x22,2))[0],
              quantity=struct.unpack('<H',m.read(ptr+0x9c,2))[0],
              flags=hex(m.read(ptr+0x46,1)[0]),color=m.read(ptr+0x9e,1)[0],
              owner=hex(m.dword(ptr+0x98)))
 def container(owner,offset,count):
  array=m.dword(owner+offset);rows=[]
  if array:
   for slot in range(count):
    ptr=m.dword(array+slot*4)
    if ptr:rows.append(dict(slot=slot,**item(ptr)))
  return rows
 if not player:return {'unavailable':'No active player'}
 target=m.dword(player+0x3cb0);buckets=m.dword(0x58dd20)
 count=m.dword(0x58dd24);target_pointer=0
 if buckets and 0<count<=1000003:
  node=m.dword(buckets+((target>>4)%count)*4)
  for _ in range(128):
   if not node:break
   if m.dword(node+8)==target:target_pointer=m.dword(node+12);break
   node=m.dword(node)
 target_definition=struct.unpack('<H',m.read(target_pointer+0x20,2))[0] if target_pointer else None
 target_motion=struct.unpack('<H',m.read(target_pointer+0x22,2))[0] if target_pointer else None
 return dict(bag=container(player,0x40c8,42),quick=container(player,0x4298,21),
             cursor={hex(offset):item(m.dword(ui+offset)) for offset in (0x12e8,0x12f0,0x1800)} if ui else {},
             target=target,target_definition=target_definition,target_motion=target_motion,
             target_bag=container(target_pointer,0x40c8,42) if target_motion in range(170,180) else [])

def combat_snapshot(m):
 """Fields used by the isolated original fireball probe; no memory writes."""
 player=m.dword(0x58ccc0);ui=m.dword(0x58cc84)
 if not player:return {'unavailable':'No active player'}
 return dict(selected=m.dword(0x5562c4),hp=struct.unpack('<H',m.read(player+0x66,2))[0],
             mp=m.dword(player+0x4500),pp=m.dword(player+0x44fc),
             queue=m.dword(player+0x3ca0),argument_count=m.dword(player+0x3ca4),
             field_3ca8=hex(m.dword(player+0x3ca8)),selection=m.dword(player+0x3cac),
             target=m.dword(player+0x3cb0),motion=list(m.read(player+0x22,4)),
             dialogue=m.dword(player+0x3fa8),suppression=m.dword(0x58173c),
             held=hex(m.dword(ui+0x12e8)) if ui else None)

def watch_dialogue(seconds=0,inventory=False,manifest=None,combat=False):
 """Observe changes for at most60 seconds; never launch/control/write a client."""
 deadline=time.monotonic()+seconds;previous=None
 while True:
  memory=None
  try:
   memory=ClientMemory(manifest)
   reader=combat_snapshot if combat else inventory_snapshot if inventory else dialogue_snapshot
   snapshot=reader(memory)
  except (OSError,ValueError,FileNotFoundError) as error:
   snapshot={'unavailable':str(error)}
  finally:
   if memory is not None:memory.close()
  if snapshot!=previous:
   print(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(),state=snapshot),
                    ensure_ascii=False),flush=True)
   previous=snapshot
  if time.monotonic()>=deadline:return
  time.sleep(min(0.2,max(0,deadline-time.monotonic())))

if __name__=='__main__':
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument('--dialogue',action='store_true')
 parser.add_argument('--inventory',action='store_true')
 parser.add_argument('--combat',action='store_true')
 parser.add_argument('--watch',type=float,default=0,metavar='SECONDS')
 parser.add_argument('--test-session',type=Path,help='Owned isolated playtest session.json under runs/')
 args=parser.parse_args()
 if not 0<=args.watch<=60:parser.error('--watch must be between0 and60 seconds')
 modes=sum((args.dialogue,args.inventory,args.combat))
 if modes>1:parser.error('Choose one diagnostic mode')
 if args.watch and not modes:parser.error('--watch requires a diagnostic mode')
 if args.test_session and not modes:parser.error('--test-session requires a read-only diagnostic mode')
 if modes:
  watch_dialogue(args.watch,args.inventory,args.test_session,args.combat)
  raise SystemExit(0)
 m=ClientMemory()
 try:
  ui=m.dword(0x5847fc)
  for n,a in [('ui',0x5847fc),('player',0x58ccc0),('field',0x58cce4),('login',ui+0xa8),('selection',ui+0xac),('creation',ui+0xb0),('other',ui+0xb4)]: print(n,hex(m.dword(a)))
  creation=m.dword(ui+0xb0)
  if creation:
   ptr=m.dword(creation+0xebc)
   print('preview',hex(ptr))
   if ptr: (ROOT/'inspection/player-preview.bin').write_bytes(m.read(ptr,0x4a20))
 finally: m.close()
