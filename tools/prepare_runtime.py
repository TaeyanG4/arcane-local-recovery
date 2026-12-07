"""Version 2.19.0: preserve player hotkeys and preferences when preparing again."""
from _bootstrap import ROOT
from pathlib import Path
import hashlib
import json
import re
import shutil
import argparse
from datetime import datetime
from arcane.display_settings import apply_settings
from arcane.client_input_patch import apply_input_patch, verify_input_patch
from arcane.client_dialog_patch import apply_dialog_patch, verify_dialog_patch, verify_native_off
from arcane.client_arrival_patch import apply_arrival_patch, verify_arrival_patch, verify_arrival_off
from arcane.client_shop_patch import apply_shop_patch, verify_shop_patch, verify_shop_off
from arcane.client_sell_patch import apply_sell_patch, verify_sell_patch
from arcane.client_potion_patch import apply_potion_patch, verify_potion_patch
from arcane.client_position_patch import apply_position_patch, verify_position_patch
from arcane.client_projectile_patch import apply_projectile_patch, verify_projectile_patch
from arcane.client_arrow_patch import apply_arrow_patch, verify_arrow_patch
from arcane.client_loot_shop_patch import apply_loot_shop_patch, verify_loot_shop_patch
from arcane.client_vitals_patch import apply_vitals_patch, verify_vitals_patch
from arcane.client_equipment_sale_patch import apply_equipment_sale_patch, verify_equipment_sale_patch
from arcane.client_frontier_patch import apply_frontier_patch, verify_frontier_patch, apply_infected_patch, verify_infected_patch, apply_casters_patch, verify_casters_patch, apply_pashat_patch, verify_pashat_patch, apply_ice_patch, verify_ice_patch, apply_bank_patch, verify_bank_patch
from arcane.client_image import verify_windows_image_bytes

SOURCE = ROOT / 'inspection/extracted/Program_Executable_Files'
RUNTIME = ROOT / 'runtime'
ASSET_DIRS = ('client', 'field', 'font', 'Music', 'sound', 'sprite', 'tile')


def build_client(original, native_dialogue=True, arrival=True, shop=True, sell=None, potions=None, positions=None, projectiles=None, arrows=None, loot_shop=None, regional=None, vitals=None, equipment_sale=False, frontier=False, infected=False, casters=False, pashat=False, ice=False, bank=False):
    arrival = native_dialogue and arrival
    shop = arrival and shop
    sell = shop if sell is None else sell
    if sell and not shop:
        raise ValueError('Native sale requires native shop, arrival and dialogue')
    potions = sell if potions is None else potions
    if potions and not sell:
        raise ValueError('Dual potions require native sale, shop, arrival and dialogue')
    positions = potions if positions is None else positions
    if positions and not potions:
        raise ValueError('Position reports require the dual-potion client')
    projectiles = positions if projectiles is None else projectiles
    if projectiles and not positions:
        raise ValueError('Projectile control requires position reports')
    arrows = projectiles if arrows is None else arrows
    if arrows and not projectiles:
        raise ValueError('Arrow control requires projectile control')
    loot_shop = arrows if loot_shop is None else loot_shop
    if loot_shop and not arrows:
        raise ValueError('Loot sale requires arrow control')
    regional = loot_shop if regional is None else regional
    if regional and not loot_shop:
        raise ValueError('Regional hunting requires loot sale')
    vitals = regional if vitals is None else vitals
    if vitals and not regional:
        raise ValueError('Creature vitals require regional hunting')
    if bank and not ice:raise ValueError("Bank requires Ice Arrow runtime")
    if ice and not pashat:raise ValueError("Ice Arrow requires Pashat runtime")
    if pashat and not casters:
        raise ValueError("Pashat requires caster runtime")
    if casters and not infected:
        raise ValueError('Caster hunting requires infected runtime')
    if infected and not frontier:
        raise ValueError('Infected hunting requires frontier runtime')
    if frontier and not equipment_sale:
        raise ValueError('Frontier hunting requires equipment sale runtime')
    if equipment_sale and not vitals:
        raise ValueError('Equipment sale requires the modern vitals runtime')
    if hashlib.sha256(original).hexdigest() != 'ec18c52895e2726bd4619ed3ced517f9d8813d6615d6007fe2b51100902c3f6a':
        raise RuntimeError('Original Main.exe does not match the audited build')
    data = bytearray(original)
    patches = []

    def patch(offset, old, new, reason):
        if data[offset:offset + len(old)] != old:
            raise RuntimeError(f'Unexpected original bytes at {offset:#x}')
        if len(old) != len(new):
            raise ValueError('Patches must preserve executable length')
        data[offset:offset+len(old)] = new
        patches.append({'offset':hex(offset),'old':old.hex(),'new':new.hex(),'reason':reason})

    # In this PE, .text file offsets equal RVA. InitInstance checks installation
    # registry metadata unless mode==test. Keep online mode and its address/port,
    # but take the existing post-check branch so no installation registry is needed.
    patch(0xb25ed,b'\x74\x2f',b'\xeb\x2f','Skip obsolete installation-registry check; preserve online mode')
    for match in list(re.finditer(rb'(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9.])', original)):
        ip=match.group()
        if all(int(x)<=255 for x in ip.split(b'.')) and len(ip)>=9:
            patch(match.start(),ip,b'127.0.0.1'.ljust(len(ip),b'\0'),'Redirect embedded historical IPv4 address to loopback')

    apply_input_patch(data,patch)
    verify_input_patch(data)
    if native_dialogue:
        apply_dialog_patch(data,patch)
        verify_dialog_patch(data)
        if arrival:
            arrival_details=apply_arrival_patch(data,patch)
            verify_arrival_patch(data,require_fingerprint=True)
            if shop:
                shop_details=apply_shop_patch(data,patch)
                verify_shop_patch(data)
                if sell:
                    sell_details=apply_sell_patch(data,patch)
                    verify_sell_patch(data)
                    if potions:
                        potion_details=apply_potion_patch(data,patch)
                        verify_potion_patch(data)
                        if positions:
                            position_details=apply_position_patch(data,patch)
                            verify_position_patch(data)
                            if projectiles:
                                projectile_details=apply_projectile_patch(data,patch)
                                verify_projectile_patch(data)
                                if arrows:
                                    arrow_details=apply_arrow_patch(data,patch)
                                    verify_arrow_patch(data)
                                    if loot_shop:
                                        loot_details=apply_loot_shop_patch(data,patch,regional=regional)
                                        verify_loot_shop_patch(data,regional=regional)
            else:
                verify_shop_off(data)
        else:
            verify_arrival_off(data)
    else:
        verify_native_off(data)

    if vitals:
        vitals_details = apply_vitals_patch(data, patch)
        verify_vitals_patch(data)
    if equipment_sale:
        equipment_sale_details = apply_equipment_sale_patch(data, patch)
    if frontier:
        apply_frontier_patch(data, patch)
    if infected:
        apply_infected_patch(data, patch)
    if casters:
        apply_casters_patch(data, patch)
    if pashat:
        apply_pashat_patch(data, patch)
    if ice: apply_ice_patch(data,patch)
    if bank: apply_bank_patch(data,patch)
    return bytes(data), dict(original_sha256=hashlib.sha256(original).hexdigest(), patched_sha256=hashlib.sha256(data).hexdigest(), native_dialogue=native_dialogue, arrival=arrival, shop=shop, sell=sell, potions=potions, positions=positions, projectiles=projectiles, arrows=arrows, loot_shop=loot_shop, regional=regional, vitals=vitals, equipment_sale=equipment_sale, frontier=frontier, infected=infected, casters=casters, pashat=pashat, ice=ice, bank=bank, arrival_details=arrival_details if arrival else None, shop_details=shop_details if shop else None, sell_details=sell_details if sell else None, potion_details=potion_details if potions else None, position_details=position_details if positions else None, projectile_details=projectile_details if projectiles else None, arrow_details=arrow_details if arrows else None, loot_details=loot_details if loot_shop else None, vitals_details=vitals_details if vitals else None, patches=patches)

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE,
                        help='Original installed/extracted Arcane folder containing Main.exe')
    parser.add_argument('--wrapper', type=Path,
                        default=ROOT/'tools/cnc-ddraw-7.1.0.0/ddraw.dll')
    parser.add_argument('--check', action='store_true', help='Validate and build in memory only')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--bank-off', action='store_true', help='Use the previous image without bank storage')
    mode.add_argument('--ice-off', action='store_true', help='Use the previous Pashat image without Ice Arrow')
    mode.add_argument('--pashat-off', action='store_true', help='Use the previous image without Pashat Fireball')
    mode.add_argument('--casters-off', action='store_true', help='Use the previous image without Beholder and Confusion')
    mode.add_argument('--infected-off', action='store_true', help='Use the previous image without Slime and Zombie hunting')
    mode.add_argument('--frontier-off', action='store_true', help='Use the previous modern image without Orc and Goblin hunting')
    mode.add_argument('--equipment-sale-off', action='store_true', help='Use the previous modern image without equipment resale')
    mode.add_argument('--regional-off', action='store_true', help='Use the previous loot sale image without regional hunting')
    mode.add_argument('--vitals-off', action='store_true', help='Use the previous regional image without creature maximum-HP metadata')
    mode.add_argument('--loot-shop-off', action='store_true', help='Use the accepted arrow image without James loot sale')
    mode.add_argument('--arrows-off', action='store_true', help='Use the accepted PFX1 image without NPC arrow control')
    mode.add_argument('--projectiles-off', action='store_true', help='Use the accepted position-report client without projectile control')
    mode.add_argument('--positions-off', action='store_true', help='Use the accepted arrival-only HP/MP purchase and sale client')
    mode.add_argument('--mp-shop-off', action='store_true', help='Use the accepted HP-only purchase and sale client')
    mode.add_argument('--sell-off', action='store_true')
    mode.add_argument('--shop-off', action='store_true')
    mode.add_argument('--arrival-off', action='store_true')
    mode.add_argument('--native-off', action='store_true')
    args = parser.parse_args(argv)
    source = args.source.resolve()
    required = ['Main.exe', 'Arcane.cfg', 'Arcane.res', *ASSET_DIRS]
    missing = [name for name in required if not (source/name).exists()]
    if missing:
        parser.error('Original client is incomplete: ' + ', '.join(missing))
    if not args.wrapper.is_file():
        parser.error('cnc-ddraw 7.1.0.0 ddraw.dll is missing; see docs/user/installation.md')
    native = not args.native_off
    arrival = native and not args.arrival_off
    shop = arrival and not args.shop_off
    sell = shop and not args.sell_off
    potions = sell and not args.mp_shop_off
    positions = potions and not args.positions_off
    projectiles = positions and not args.projectiles_off
    arrows = projectiles and not args.arrows_off
    loot_shop = arrows and not args.loot_shop_off
    regional = loot_shop and not args.regional_off
    vitals = regional and not args.vitals_off
    equipment_sale = vitals and not args.equipment_sale_off
    frontier = equipment_sale and not args.frontier_off
    infected = frontier and not args.infected_off
    casters = infected and not args.casters_off
    pashat = casters and not args.pashat_off
    ice = pashat and not args.ice_off
    bank = ice and not args.bank_off
    data, manifest = build_client((source/'Main.exe').read_bytes(), native, arrival, shop, sell,
        potions, positions, projectiles, arrows, loot_shop, regional, vitals, equipment_sale,
        frontier, infected, casters, pashat, ice, bank)
    verify_windows_image_bytes(data)
    manifest.update(wrapper_sha256=hashlib.sha256(args.wrapper.read_bytes()).hexdigest(),
                    wrapper_source='https://github.com/FunkyFr3sh/cnc-ddraw/releases/tag/v7.1.0.0')
    if args.check:
        print(json.dumps(manifest, indent=2))
        print('Check OK. Runtime unchanged and no game started.')
        return 0
    # Keep an unmodified original for the native regression suite.
    if source != SOURCE.resolve():
        SOURCE.mkdir(parents=True, exist_ok=True)
        existing = SOURCE/'Main.exe'
        if existing.exists() and existing.read_bytes() != (source/'Main.exe').read_bytes():
            raise RuntimeError('A different original Main.exe is already preserved')
        for name in required:
            src, dst = source/name, SOURCE/name
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
    RUNTIME.mkdir(exist_ok=True)
    for name in ASSET_DIRS:
        shutil.copytree(source/name, RUNTIME/name, dirs_exist_ok=True)
    for name in ('Arcane.res', 'PInfo.dat', 'pInfo.bak'):
        if (source/name).is_file():
            shutil.copy2(source/name, RUNTIME/name)
    previous = RUNTIME/'ArcaneLocal.exe'
    if previous.exists() and previous.read_bytes() != data:
        shutil.copy2(previous, RUNTIME/f'ArcaneLocal.exe.before-prepare-{datetime.now():%Y%m%d-%H%M%S}')
    previous.write_bytes(data)
    shutil.copy2(args.wrapper, RUNTIME/'ddraw.dll')
    apply_settings(runtime=RUNTIME)
    # The native client persists custom ability keys in this file. Preparing
    # newer binaries must not replace an existing player's configuration.
    cfg_path = RUNTIME/'Arcane.cfg'
    if not cfg_path.exists():
        cfg = (source/'Arcane.cfg').read_bytes()
        cfg = re.sub(rb'(?m)^account[^\r\n]*', b'account local', cfg)
        # Exclusive creation also protects a configuration appearing between
        # the existence check and opening the file.
        with cfg_path.open('xb') as stream:
            stream.write(cfg)
    (ROOT/'logs').mkdir(exist_ok=True)
    (ROOT/'logs/client-patches.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print('Prepared runtime/ArcaneLocal.exe. Start with Start_Arcane.cmd.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
