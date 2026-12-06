"""Version 1.9.0: bounded key-then-click for combat timing without screenshot latency.

No memory writes, network requests, save changes, or production-client mode.
Each invocation performs one input or one key/click pair and captures its outcome.
"""
import argparse
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from _bootstrap import ROOT


def validated_session(path):
    path=Path(path).resolve()
    if not path.is_relative_to((ROOT/'runs').resolve()):
        raise ValueError('Only test manifests under runs/ are allowed')
    session=json.loads(path.read_text(encoding='utf-8'))
    expected=(path.parent/'runtime/ArcaneLocal.exe').resolve()
    if (session.get('actual_saves_used') is not False or session.get('ended')
            or Path(session.get('exe','')).resolve()!=expected
            or not isinstance(session.get('pid'),int) or session['pid']<=0):
        raise ValueError('Not an active isolated game session')
    if Path(session.get('save','')).resolve()!=(path.parent/'playtest.sqlite3').resolve():
        raise ValueError('Unexpected test save path')
    return path,session


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--session',type=Path,required=True)
    group=p.add_mutually_exclusive_group()
    group.add_argument('--click',nargs=2,type=int,metavar=('X','Y'))
    group.add_argument('--move',nargs=2,type=int,metavar=('X','Y'),help='Move the pointer without any button transition')
    group.add_argument('--key',choices=list('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')+['ESC','ENTER','TAB','SPACE','HANGUL','BACKSPACE'])
    group.add_argument('--key-click',nargs=3,metavar=('KEY','X','Y'),help='Press an alphanumeric key then click the already observed target')
    group.add_argument('--text',help='1..120 printable ASCII characters; never submits Enter')
    p.add_argument('--right',action='store_true')
    p.add_argument('--hold-ms',type=int,default=120)
    p.add_argument('--settle-ms',type=int,default=200)
    args=p.parse_args()
    if args.key_click:
        key,x,y=args.key_click
        if key not in list('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'):
            p.error('--key-click supports one alphanumeric key')
        try:args.key_click=(key,int(x),int(y))
        except ValueError:p.error('--key-click coordinates must be integers')
    limit=5000 if args.click else 250
    if not 40<=args.hold_ms<=limit or not 0<=args.settle_ms<=1000:
        p.error(f'Input duration must be40..{limit}ms and settle0..1000ms')
    if args.right and not args.click:p.error('--right requires --click')
    if args.text is not None and (not 1<=len(args.text)<=120 or
                                 any(not 32<=ord(ch)<=126 for ch in args.text)):
        p.error('--text requires1..120 printable ASCII characters without control keys')
    manifest,session=validated_session(args.session)
    # This existing read-only wrapper checks the current PID's actual image path.
    from read_client_state import ClientMemory
    memory=ClientMemory(manifest)
    try:
        u=c.WinDLL('user32',use_last_error=True)
        u.SetProcessDPIAware()
        u.GetWindowThreadProcessId.argtypes=[w.HWND,c.POINTER(w.DWORD)]
        u.GetForegroundWindow.restype=w.HWND
        u.GetWindowRect.argtypes=[w.HWND,c.POINTER(w.RECT)]
        u.SetForegroundWindow.argtypes=[w.HWND]
        u.ShowWindow.argtypes=[w.HWND,c.c_int]
        u.IsWindowVisible.argtypes=[w.HWND]
        u.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,c.c_int]
        callback=c.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
        u.EnumWindows.argtypes=[callback,w.LPARAM]
        windows=[]
        @callback
        def find(hwnd,unused):
            pid=w.DWORD();u.GetWindowThreadProcessId(hwnd,c.byref(pid))
            if pid.value==session['pid'] and u.IsWindowVisible(hwnd):
                name=c.create_unicode_buffer(256)
                u.GetClassNameW(hwnd,name,len(name))
                if name.value=='MyNewClass':windows.append(hwnd)
            return True
        u.EnumWindows(find,0)
        if len(windows)!=1:raise ValueError('Expected exactly one visible owned game window')
        hwnd=windows[0]
        u.ShowWindow(hwnd,9);u.SetForegroundWindow(hwnd)
        time.sleep(.05)
        if u.GetForegroundWindow()!=hwnd:raise ValueError('Owned test window did not gain focus')
        rect=w.RECT()
        if not u.GetWindowRect(hwnd,c.byref(rect)):raise c.WinError(c.get_last_error())
        class Mouse(c.Structure):
            _fields_=[('dx',w.LONG),('dy',w.LONG),('data',w.DWORD),('flags',w.DWORD),('time',w.DWORD),('extra',c.c_size_t)]
        class Keyboard(c.Structure):
            _fields_=[('vk',w.WORD),('scan',w.WORD),('flags',w.DWORD),('time',w.DWORD),('extra',c.c_size_t)]
        class Payload(c.Union):
            _fields_=[('mouse',Mouse),('keyboard',Keyboard)]
        class Input(c.Structure):
            _fields_=[('type',w.DWORD),('payload',Payload)]
        u.SendInput.argtypes=[w.UINT,c.POINTER(Input),c.c_int]
        u.SendInput.restype=w.UINT
        def send(value):
            if u.SendInput(1,c.byref(value),c.sizeof(value))!=1:raise c.WinError(c.get_last_error())
        def keyboard(vk,up=False):
            return Input(1,Payload(keyboard=Keyboard(vk,0,2 if up else 0,0,0)))
        def mouse(up=False):
            flag=(0x10 if up else 0x08) if args.right else (0x04 if up else 0x02)
            return Input(0,Payload(mouse=Mouse(0,0,0,flag,0,0)))
        def press(down,up):
            if u.GetForegroundWindow()!=hwnd:raise ValueError('Test window lost focus before input')
            try:
                send(down)
                deadline=time.monotonic()+args.hold_ms/1000
                while time.monotonic()<deadline:
                    if u.GetForegroundWindow()!=hwnd:
                        raise ValueError('Test window lost focus during held input')
                    time.sleep(min(.05,max(0,deadline-time.monotonic())))
            finally:
                send(up)
        action={'kind':'capture'}
        if args.click or args.move or args.key_click:
            x,y=args.click or args.move or args.key_click[1:]
            if not (8<=x<rect.right-rect.left-8 and 31<=y<rect.bottom-rect.top-8):
                raise ValueError('Click must be inside the test game client, excluding window chrome')
            u.SetCursorPos(rect.left+x,rect.top+y)
            # Original polling computes the hover target on a separate frame.
            # Let cursor motion reach that frame before the button transition.
            time.sleep(.12)
            if u.GetForegroundWindow()!=hwnd:raise ValueError('Test window lost focus before input')
            if args.key_click:
                action=dict(kind='key_click',key=args.key_click[0],xy=[x,y],hold_ms=args.hold_ms,gap_ms=20)
            elif args.click:
                down,up=mouse(),mouse(True)
                action=dict(kind='click',xy=args.click,right=args.right,hold_ms=args.hold_ms)
            else:
                action=dict(kind='move',xy=args.move)
        elif args.key:
            vk={'ESC':27,'ENTER':13,'TAB':9,'SPACE':32,'HANGUL':0x15,'BACKSPACE':8}.get(args.key,ord(args.key[0]))
            if u.GetForegroundWindow()!=hwnd:raise ValueError('Test window lost focus before input')
            down,up=keyboard(vk),keyboard(vk,True)
            action=dict(kind='key',key=args.key,hold_ms=args.hold_ms)
        if args.key_click:
            vk=ord(args.key_click[0])
            press(keyboard(vk),keyboard(vk,True))
            time.sleep(.02)
            press(mouse(),mouse(True))
        elif args.text is not None:
            action=dict(kind='text',text=args.text,hold_ms=args.hold_ms)
            for ch in args.text:
                if u.GetForegroundWindow()!=hwnd:raise ValueError('Test window lost focus before text')
                down=Input(1,Payload(keyboard=Keyboard(0,ord(ch),4,0,0)))
                up=Input(1,Payload(keyboard=Keyboard(0,ord(ch),6,0,0)))
                try:
                    send(down);time.sleep(args.hold_ms/1000)
                finally:
                    send(up)
        elif args.click or args.key:
            press(down,up)
        time.sleep(args.settle_ms/1000)
        if u.GetForegroundWindow()!=hwnd:raise ValueError('Test window lost focus before capture')
        from PIL import ImageGrab
        now=datetime.now(timezone.utc)
        capture=manifest.parent/('input-'+now.strftime('%Y%m%dT%H%M%S%fZ')+'.png')
        bounds=(rect.left,rect.top,rect.right,rect.bottom)
        ImageGrab.grab(bbox=bounds,all_screens=True).save(capture)
        result=dict(time=now.isoformat(),pid=session['pid'],hwnd=hwnd,action=action,
                    screenshot=str(capture),bounds=bounds,scale=1,
                    input_sent=bool(args.click or args.move or args.key or args.key_click or args.text),
                    verification='unverified until screenshot or game state is inspected')
        with (manifest.parent/'input-actions.jsonl').open('a',encoding='utf-8') as out:
            out.write(json.dumps(result,ensure_ascii=False)+'\n')
        print(json.dumps(result,ensure_ascii=False))
    finally:
        memory.close()


if __name__=='__main__':main()
