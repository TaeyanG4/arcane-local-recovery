"""Version 1.24.0: include axe weapon, growth and native catalog regressions."""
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
        suite = loader.loadTestsFromNames(["test_rust_compat", "test_rust_store", "test_rust_fields", "test_navigation", "test_dungeon_navigation", "test_rust_world", "test_rust_server", "test_rust_migration", "test_rust_launcher", "test_fireball", "test_magic_potion", "test_client_potion_patch", "test_client_position", "test_monster_movement", "test_dungeon_creatures", "test_dungeon_campaign", "test_journey", "test_loot_economy", "test_city_supply", "test_stiletto", "test_axes", "test_soul_support", "test_medicine", "test_client_loot_shop", "test_monster_ai", "test_client_projectile", "test_projectile_control", "test_client_arrow", "test_arrows"])
    elif args.suite == "full":
        suite = loader.discover(str(ROOT / "tests"))
    else:
        suite = loader.loadTestsFromNames([
            "test_display_settings", "test_inventory_store", "test_client_window", "test_publication",
            "test_client_image.ImagePreparationTests",
            "test_rust_launcher.LauncherTests", "test_rust_launcher.RustProcessTests",
        ])
    if args.suite == "rust" and not args.module:
        suite.addTests(loader.loadTestsFromName("test_nutrition"))
        suite.addTests(loader.loadTestsFromName("test_regional_hunting"))
        suite.addTests(loader.loadTestsFromName("test_creature_vitals"))
        suite.addTests(loader.loadTestsFromName("test_client_vitals"))
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
