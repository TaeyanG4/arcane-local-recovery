"""Run the local client and preserve process/protocol diagnostics."""
import subprocess
import sys
from pathlib import Path
from datetime import datetime
from arcane.local_probe import BUILD,create_server,log
from arcane.display_settings import apply_settings, show_settings
from arcane.client_window import check_startup_window
from arcane.client_input_patch import verify_input_patch
from arcane.client_dialog_patch import verify_dialog_patch, verify_native_off
from arcane.client_arrival_patch import verify_arrival_patch, verify_arrival_off
from arcane.client_shop_patch import verify_shop_patch, verify_shop_off

ROOT=Path(__file__).resolve().parents[1]
def main():
    if sys.argv[1:]==['--display-settings']:
        show_settings()
        return 0
    if sys.argv[1:] not in ([],['--shop-off'],['--arrival-off'],['--native-off']):
        raise RuntimeError('Usage: python -m arcane.launch_local [--shop-off | --arrival-off | --native-off]')
    native_dialogue=sys.argv[1:]!=['--native-off']
    arrival=native_dialogue and sys.argv[1:]!=['--arrival-off']
    shop=arrival and sys.argv[1:]!=['--shop-off']
    exe=ROOT/'runtime/ArcaneLocal.exe'
    if not exe.is_file():raise RuntimeError('ArcaneLocal.exe is missing')
    runtime_bytes=exe.read_bytes()
    verify_input_patch(runtime_bytes)
    if native_dialogue:
        verify_dialog_patch(runtime_bytes)
        if arrival:
            if shop: verify_shop_patch(runtime_bytes,require_fingerprint=True)
            else: verify_shop_off(runtime_bytes)
        else: verify_arrival_off(runtime_bytes)
    else: verify_native_off(runtime_bytes)
    try:server=create_server(native_dialogue=native_dialogue,native_shop=shop)
    except OSError as exc:
        raise RuntimeError(f'Local port 6100 is in use. Close an earlier restoration launcher first. {exc}')
    process=None
    try:
        display=apply_settings()
        backup=server.store.backup()
        print(f'Arcane local restoration - {BUILD}',flush=True)
        print('Login: ID = local / Password = local',flush=True)
        print('Map: press I, then right-click the map item. Chat: !map',flush=True)
        print(f"Display: {display['width']}x{display['height']} / {display['mode']} (settings: python -m arcane.display_settings)",flush=True)
        print('Character saves, 44 fields, training combat, NPC economy, Buckler and Dagger equipment.',flush=True)
        print('Native NPC menu: ON' if native_dialogue else 'Native NPC menu: OFF (v7 rollback)',flush=True)
        print('Normal arrival report: ON' if arrival else 'Normal arrival report: OFF',flush=True)
        print('Kelly native purchase: ON' if shop else 'Kelly native purchase: OFF',flush=True)
        print('Chat: !map !exits !go K08 !maps 야외 !maps 특수 !travel K09 !home !help !save !where',flush=True)
        print('NPC: click Kelly for potion purchase / !talk 조교 / !quest accept / !quest turnin / !quest reward (Buckler, STR 15) / !talk 켈리 / !shop 켈리 / !talk 올가 / !sell 닭고기',flush=True)
        print('Dagger: instructor reward after quest / !quest dagger / STR 10, Sword level 1 / slot 16.',flush=True)
        print(f'Save file: {server.store.path}',flush=True)
        print(f'Backup: {backup}',flush=True)
        print('Close the game first; this window finishes saving before exit.',flush=True)
        log('launching ArcaneLocal.exe online 127.0.0.1')
        process=subprocess.Popen([str(exe),'online','127.0.0.1'],cwd=exe.parent)
        (ROOT/'logs/client-process.json').write_text(__import__('json').dumps({'pid':process.pid,'exe':str(exe),'started':datetime.now().isoformat()},indent=2),encoding='utf-8')
        check_startup_window(process, exe, display, log)
        code=process.wait()
        log(f'client exited code={code} hex={code & 0xffffffff:#010x}')
    except KeyboardInterrupt:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait()
    finally:
        server.shutdown();server.server_close()
        log('server_stopped saves_flushed')
    return code if 'code' in locals() else 1

if __name__=='__main__':
    try:sys.exit(main())
    except Exception as exc:
        print(f'ERROR: {exc}',flush=True)
        sys.exit(1)
