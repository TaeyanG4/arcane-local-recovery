"""Read only this workspace's running ArcaneLocal process for restoration diagnostics."""
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import struct
ROOT=Path(__file__).resolve().parents[1]
k=c.WinDLL('kernel32',use_last_error=True)
k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]; k.OpenProcess.restype=w.HANDLE
k.ReadProcessMemory.argtypes=[w.HANDLE,c.c_void_p,c.c_void_p,c.c_size_t,c.POINTER(c.c_size_t)]; k.ReadProcessMemory.restype=w.BOOL
k.QueryFullProcessImageNameW.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,c.POINTER(w.DWORD)]; k.QueryFullProcessImageNameW.restype=w.BOOL
k.CloseHandle.argtypes=[w.HANDLE]
class ClientMemory:
 def __init__(self):
  pid=json.loads((ROOT/'logs/client-process.json').read_text())['pid']
  self.handle=k.OpenProcess(0x1010,False,pid)
  if not self.handle: raise OSError(c.get_last_error(),'Game is not running')
  buf=c.create_unicode_buffer(32768); n=w.DWORD(len(buf))
  if not k.QueryFullProcessImageNameW(self.handle,0,buf,c.byref(n)): raise OSError(c.get_last_error())
  if Path(buf.value).resolve()!= (ROOT/'runtime/ArcaneLocal.exe').resolve(): raise ValueError('Unexpected process path')
 def read(self,addr,size):
  buf=c.create_string_buffer(size); done=c.c_size_t()
  if not k.ReadProcessMemory(self.handle,addr,buf,size,c.byref(done)): raise OSError(c.get_last_error(),hex(addr))
  return buf.raw[:done.value]
 def dword(self,addr): return struct.unpack('<I',self.read(addr,4))[0]
 def close(self): k.CloseHandle(self.handle)
if __name__=='__main__':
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
