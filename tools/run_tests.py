"""Version 1.56.0: include guarded bank storage, migration and native contracts."""
import importlib.abc
import importlib.util
from pathlib import Path
import argparse
import os
import subprocess
import sys
import unittest

from _bootstrap import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("core", "full", "rust"), default="core")
    parser.add_argument("--module", action="append", help="run a selected test module (repeatable)")
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.suite == "rust":
        manifest = ROOT / "arcane/rust/Cargo.toml"
        result = subprocess.run(["cargo", "test", "--locked", "--manifest-path", str(manifest)], check=False)
        if result.returncode:
            return result.returncode
        binary = ROOT / "arcane/rust/target/debug" / ("arcane-compat.exe" if os.name == "nt" else "arcane-compat")
        if not binary.is_file():
            raise RuntimeError("cargo test did not build the Rust compatibility executable")
        os.environ["ARCANE_RUST_COMPAT"] = str(binary)
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tools")]
    # Research fixtures prepend their preserved checkout to sys.path. Keep all
    # test module imports in this candidate, regardless of test ordering.
    class CandidateTests(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if path is None and fullname.startswith("test_"):
                source=ROOT/"tests"/(fullname+".py")
                if source.is_file():
                    return importlib.util.spec_from_file_location(fullname,source)
            return None
    sys.meta_path.insert(0,CandidateTests())
    from _legacy_support import install
    install()
    # Linked, preserved research adds its own tools directory to sys.path.
    # Bind the builder first so tests cannot silently build an older checkout.
    import prepare_runtime
    if prepare_runtime.ROOT != ROOT:
        raise RuntimeError('Test runtime builder belongs to another checkout')
    loader = unittest.TestLoader()
    if args.module:
        suite = loader.loadTestsFromNames(args.module)
    elif args.suite == "rust":
        suite = loader.loadTestsFromNames(["test_rust_compat", "test_rust_store", "test_rust_fields", "test_navigation", "test_dungeon_navigation", "test_rust_world", "test_rust_server", "test_rust_migration", "test_rust_launcher", "test_fireball", "test_magic_potion", "test_client_potion_patch", "test_client_position", "test_monster_movement", "test_dungeon_creatures", "test_dungeon_campaign", "test_journey", "test_loot_economy", "test_city_supply", "test_stiletto", "test_axes", "test_leather_armor", "test_starter_clothing", "test_soul_support", "test_medicine", "test_client_loot_shop", "test_monster_ai", "test_client_projectile", "test_projectile_control", "test_client_arrow", "test_arrows"])
    elif args.suite == "full":
        suite = loader.discover(str(ROOT / "tests"))
    else:
        suite = loader.loadTestsFromNames([
            "test_display_settings", "test_inventory_store", "test_client_window", "test_publication",
            "test_client_image.ImagePreparationTests",
            "test_rust_launcher.LauncherTests", "test_rust_launcher.RustProcessTests",
        ])
    if args.suite == "rust" and not args.module:
        suite.addTests(loader.loadTestsFromName("test_native_inventory"))
        suite.addTests(loader.loadTestsFromName("test_pickup_context"))
        suite.addTests(loader.loadTestsFromName("test_leglock"))
        suite.addTests(loader.loadTestsFromName("test_enervation"))
        suite.addTests(loader.loadTestsFromName("test_power_armor"))
        suite.addTests(loader.loadTestsFromNames(["test_daylight", "test_detect_enemy", "test_mobility"]))
        suite.addTests(loader.loadTestsFromName("test_equipment_sale"))
        suite.addTests(loader.loadTestsFromName("test_equipment_sale_world"))
        suite.addTests(loader.loadTestsFromName("test_explosion"))
        suite.addTests(loader.loadTestsFromName("test_archery"))
        suite.addTests(loader.loadTestsFromName("test_client_archery"))
        suite.addTests(loader.loadTestsFromName("test_nutrition"))
        suite.addTests(loader.loadTestsFromName("test_regional_hunting"))
        suite.addTests(loader.loadTestsFromNames(["test_frontier_native", "test_frontier_hunting", "test_ailments", "test_infected_hunting", "test_caster_hunting"]))
        suite.addTests(loader.loadTestsFromName("test_mana_recovery"))
        suite.addTests(loader.loadTestsFromName("test_meditation"))
        suite.addTests(loader.loadTestsFromName("test_pashat_fireball"))
        suite.addTests(loader.loadTestsFromName("test_ice_arrow"))
        suite.addTests(loader.loadTestsFromName("test_hotkeys"))
        suite.addTests(loader.loadTestsFromName("test_bank"))
        suite.addTests(loader.loadTestsFromName("test_return_orbs"))
        suite.addTests(loader.loadTestsFromName("test_martial_growth"))
        suite.addTests(loader.loadTestsFromName("test_higher_potions"))
        suite.addTests(loader.loadTestsFromName("test_normal_dungeon"))
        suite.addTests(loader.loadTestsFromName("test_power_blade"))
        suite.addTests(loader.loadTestsFromName("test_potion_supply"))
        suite.addTests(loader.loadTestsFromName("test_creature_vitals"))
        suite.addTests(loader.loadTestsFromName("test_client_vitals"))
    escaped=[(name,getattr(module,"__file__",None)) for name,module in sys.modules.items()
        if name.startswith("test_") and getattr(module,"__file__",None)
        and not Path(module.__file__).resolve().is_relative_to((ROOT/"tests").resolve())]
    if escaped: raise RuntimeError("Test modules escaped candidate: "+repr(escaped))
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
