"""Import aliases only for preserved pre-package research and migration fixtures.

Production code uses arcane.*. Frozen proofs may still import the old flat
names; aliases keep those proofs unchanged and use the same module instances.
"""
import importlib
import os
import sys
from pathlib import Path


def install():
    root = Path(__file__).resolve().parents[1]
    for path in (root, root / "tests", root / "tools"):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    names = (
        "arcane_protocol", "character_store", "client_arrival_patch",
        "client_dialog_patch", "client_input_patch", "client_shop_patch",
        "display_settings", "field_catalog", "local_probe", "local_world",
        "shop_protocol", "skill_rules", "world_protocol",
    )
    for name in names + (("client_window",) if os.name == "nt" else ()):
        sys.modules.setdefault(name, importlib.import_module("arcane." + name))
