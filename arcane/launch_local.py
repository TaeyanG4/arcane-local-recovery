"""Version 26.3.0: verified server-owned creature health displays."""
import json
import subprocess
import sys
from pathlib import Path
from datetime import datetime
from arcane.rust_server import RustServer, build_server
from arcane.display_settings import apply_settings, show_settings
from arcane.client_window import check_startup_window
from arcane.client_input_patch import verify_input_patch
from arcane.client_dialog_patch import verify_dialog_patch, verify_native_off
from arcane.client_arrival_patch import verify_arrival_off
from arcane.client_shop_patch import verify_shop_patch, verify_shop_off
from arcane.client_sell_patch import verify_sell_patch
from arcane.client_potion_patch import verify_potion_patch
from arcane.client_position_patch import verify_position_patch
from arcane.client_projectile_patch import verify_projectile_patch
from arcane.client_arrow_patch import verify_arrow_patch
from arcane.client_loot_shop_patch import verify_loot_shop_patch
from arcane.client_vitals_patch import verify_vitals_patch
from arcane.client_frontier_patch import verify_frontier_patch, verify_infected_patch, verify_casters_patch, verify_pashat_patch, verify_ice_patch, verify_bank_patch
from arcane.client_equipment_sale_patch import verify_equipment_sale_patch
from arcane.client_image import verify_windows_image

ROOT=Path(__file__).resolve().parents[1]
BUILD='local-world-v23-rust'


def log(message):
    line=f'{datetime.now().isoformat(timespec="seconds")} {message}'
    (ROOT/'logs').mkdir(exist_ok=True)
    with (ROOT/'logs/launcher.log').open('a',encoding='utf-8') as stream:
        stream.write(line+'\n')
    print(line,flush=True)


def wait_for_client(process, server):
    while True:
        server.ensure_alive()
        try:
            return process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            continue


def stop_client(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main():
    if sys.argv[1:]==['--display-settings']:
        show_settings()
        return 0
    if sys.argv[1:] not in ([],['--bank-off'],['--ice-off'],['--pashat-off'],['--casters-off'],['--infected-off'],['--frontier-off'],['--equipment-sale-off'],['--vitals-off'],['--regional-off'],['--loot-shop-off'],['--arrows-off'],['--projectiles-off'],['--positions-off'],['--mp-shop-off'],['--sell-off'],['--shop-off'],['--arrival-off'],['--native-off']):
        raise RuntimeError('Usage: python -m arcane.launch_local [--bank-off | --ice-off | --pashat-off | --casters-off | --infected-off | --frontier-off | --equipment-sale-off | --vitals-off | --regional-off | --loot-shop-off | --arrows-off | --projectiles-off | --positions-off | --mp-shop-off | --sell-off | --shop-off | --arrival-off | --native-off]')
    native_dialogue=sys.argv[1:]!=['--native-off']
    arrival=native_dialogue and sys.argv[1:]!=['--arrival-off']
    shop=arrival and sys.argv[1:]!=['--shop-off']
    sell=shop and sys.argv[1:]!=['--sell-off']
    potions=sell and sys.argv[1:]!=['--mp-shop-off']
    positions=potions and sys.argv[1:]!=['--positions-off']
    projectiles=positions and sys.argv[1:]!=['--projectiles-off']
    arrows=projectiles and sys.argv[1:]!=['--arrows-off']
    loot_shop=arrows and sys.argv[1:]!=['--loot-shop-off']
    regional=loot_shop and sys.argv[1:]!=['--regional-off']
    vitals=regional and sys.argv[1:]!=['--vitals-off']
    equipment_sale=vitals and sys.argv[1:]!=['--equipment-sale-off']
    frontier=equipment_sale and sys.argv[1:]!=['--frontier-off']
    infected=frontier and sys.argv[1:]!=['--infected-off']
    casters=infected and sys.argv[1:]!=['--casters-off']
    pashat=casters and sys.argv[1:]!=['--pashat-off']
    ice=pashat and sys.argv[1:]!=['--ice-off']
    bank=ice and sys.argv[1:]!=['--bank-off']
    exe=ROOT/'runtime/ArcaneLocal.exe'
    if not exe.is_file():raise RuntimeError('ArcaneLocal.exe is missing')
    runtime_bytes=exe.read_bytes()
    verify_input_patch(runtime_bytes)
    if native_dialogue:
        verify_dialog_patch(runtime_bytes)
        if arrival:
            if bank: verify_bank_patch(runtime_bytes)
            elif ice: verify_ice_patch(runtime_bytes)
            elif pashat: verify_pashat_patch(runtime_bytes)
            elif casters: verify_casters_patch(runtime_bytes)
            elif infected: verify_infected_patch(runtime_bytes)
            elif frontier: verify_frontier_patch(runtime_bytes)
            elif equipment_sale: verify_equipment_sale_patch(runtime_bytes)
            elif vitals: verify_vitals_patch(runtime_bytes)
            elif loot_shop: verify_loot_shop_patch(runtime_bytes,regional=regional)
            elif arrows: verify_arrow_patch(runtime_bytes)
            elif projectiles: verify_projectile_patch(runtime_bytes)
            elif positions: verify_position_patch(runtime_bytes)
            elif potions: verify_potion_patch(runtime_bytes)
            elif sell: verify_sell_patch(runtime_bytes)
            elif shop: verify_shop_patch(runtime_bytes,require_fingerprint=True)
            else: verify_shop_off(runtime_bytes)
        else: verify_arrival_off(runtime_bytes)
    else: verify_native_off(runtime_bytes)
    # Refuse loader errors before building a server or opening/migrating saves.
    verify_windows_image(exe)
    binary=build_server(ROOT)
    with RustServer(binary,ROOT/'saves/arcane.sqlite3',exe,ROOT/'runtime/field',
                    ROOT/'logs/server-rust.log') as server:
        expected=dict(dialogue=native_dialogue,arrival=arrival,shop=shop,sell=sell)
        if potions: expected['potions']=True
        if positions: expected['positions']=True
        if projectiles: expected['projectiles']=True
        if arrows: expected['arrows']=True
        if loot_shop: expected['loot_shop']=True
        if regional: expected['regional']=True
        if vitals: expected.update(vitals=True,archery=True,stack_transfers=True,power_armor=True,detect_enemy=True)
        if equipment_sale: expected.update(equipment_sale=True,sight=True,mobility=True)
        if frontier: expected.update(frontier=True)
        if infected: expected.update(infected=True)
        if casters: expected.update(casters=True)
        if pashat: expected.update(pashat=True)
        if ice: expected.update(ice=True)
        if bank: expected.update(bank=True)
        if server.ready['client_features']!=expected:
            raise RuntimeError('Rust server features do not match the prepared client.')
        display=apply_settings()
        print(f'Arcane local restoration - {BUILD}',flush=True)
        print('Login: ID = local / Password = local',flush=True)
        print('Map: press I, then right-click the map item. Chat: map',flush=True)
        print(f"Display: {display['width']}x{display['height']} / {display['mode']} (settings: python -m arcane.display_settings)",flush=True)
        print('Character saves, 44 fields, training combat, NPC economy, Buckler and Dagger equipment.',flush=True)
        print('Native NPC menu: ON' if native_dialogue else 'Native NPC menu: OFF (v7 rollback)',flush=True)
        print('Normal arrival report: ON' if arrival else 'Normal arrival report: OFF',flush=True)
        print('Movement position reports: ON' if positions else 'Movement position reports: OFF',flush=True)
        print('Monster pursuit and timed attacks: ON' if positions else 'Monster pursuit and timed attacks: OFF',flush=True)
        print('Projectile visual cancellation: ON' if projectiles else 'Projectile visual cancellation: OFF',flush=True)
        print('NPC arrow combat support: ON' if arrows else 'NPC arrow combat support: OFF',flush=True)
        print('Kelly / Jamie native purchase: ON' if shop else 'Kelly / Jamie native purchase: OFF',flush=True)
        print('Olga native sale: ON' if sell else 'Olga native sale: OFF',flush=True)
        print('MP potion purchase: ON' if potions else 'MP potion purchase: OFF',flush=True)
        if server.ready['startup']['migration']['to_version'] >= 12:
            print('Food / PP / food poisoning: ON. Pharmacy menu: food medicine (50 gold).',flush=True)
        print('James native loot sale: ON (bone 7 / leather 13 / Acheron blood 25 gold)' if regional else 'James native loot sale: ON (bone 7 / Acheron blood 25 gold)' if loot_shop else 'James native loot sale: OFF',flush=True)
        print('Orc/Goblin frontier hunting: ON' if frontier else 'Orc/Goblin frontier hunting: OFF',flush=True)
        print('Bank: ON' if bank else 'Bank: OFF',flush=True)
        print('Ice Arrow: ON' if ice else 'Ice Arrow: OFF',flush=True)
        print('Pashat Fireball: ON' if pashat else 'Pashat Fireball: OFF',flush=True)
        print('Beholder and Confusion: ON' if casters else 'Beholder and Confusion: OFF',flush=True)
        print('Slime/Zombie infection hunting: ON' if infected else 'Slime/Zombie infection hunting: OFF',flush=True)
        print('Yahya equipment resale: ON' if equipment_sale else 'Yahya equipment resale: OFF',flush=True)
        print('Regional hunting: ON (I08 lizards/snakes, I09 snakes)' if regional else 'Regional hunting: OFF',flush=True)
        print('Original portals: 48 links / chat: portals',flush=True)
        print('Chat: map / exits / go K08 / maps / travel K09 / home / help / save / where',flush=True)
        print('NPC: click Kelly or Jamie to buy / click Olga to sell / quest accept / quest turnin',flush=True)
        print('Equipment: quest reward (Buckler, STR 15) / quest dagger (STR 10, Sword level 1).',flush=True)
        print(f'Save file: {server.path}',flush=True)
        print(f'Backup: {server.backup}',flush=True)
        print('Close the game first; this window then stops the Rust server.',flush=True)
        process=None
        try:
            server.ensure_alive()
            log('launching ArcaneLocal.exe online 127.0.0.1')
            process=subprocess.Popen([str(exe),'online','127.0.0.1'],cwd=exe.parent)
            (ROOT/'logs/client-process.json').write_text(json.dumps({'pid':process.pid,'exe':str(exe),'started':datetime.now().isoformat()},indent=2),encoding='utf-8')
            check_startup_window(process,exe,display,log,health_check=server.ensure_alive)
            code=wait_for_client(process,server)
            log(f'client exited code={code} hex={code & 0xffffffff:#010x}')
        except KeyboardInterrupt:
            code=1
        finally:
            stop_client(process)
    log('rust_server_stopped save_lease_released')
    return code

if __name__=='__main__':
    try:sys.exit(main())
    except Exception as exc:
        print(f'ERROR: {exc}',flush=True)
        sys.exit(1)
