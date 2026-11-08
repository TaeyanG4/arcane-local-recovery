"""Run core or asset-dependent tests without starting the Windows game."""
import argparse
import os
import sys
import unittest

from _bootstrap import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("core", "full"), default="core")
    args = parser.parse_args()
    os.chdir(ROOT)
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tools")]
    from _legacy_support import install
    install()
    loader = unittest.TestLoader()
    if args.suite == "full":
        suite = loader.discover(str(ROOT / "tests"))
    else:
        suite = loader.loadTestsFromNames([
            "test_display_settings", "test_inventory_store", "test_client_window", "test_publication",
        ])
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
