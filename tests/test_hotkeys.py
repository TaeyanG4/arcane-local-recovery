"""Version 1.0.0: original ability-key contract and re-preparation retention."""
from contextlib import ExitStack, redirect_stdout
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import prepare_runtime as prepare

ROOT=Path(__file__).resolve().parents[1]

class AbilityHotkeyTests(unittest.TestCase):
    def test_original_hover_register_reassign_save_reload_and_key_action(self):
        sys.path.insert(0,str(ROOT/"inspection/astra-first-skill"))
        from probe_skill_integration import hotkeys_probe
        result={}
        hotkeys_probe(result)
        self.assertEqual(len(result["cases"]),5)
        self.assertEqual(result["reloaded_action"][0]["args"],[(7,1020)])
        # The shipping candidate retains the exact native keyboard/config
        # functions exercised here; unrelated patches are tested separately.
        import pefile
        original=pefile.PE(str(prepare.SOURCE/"Main.exe")).get_memory_mapped_image()
        current=pefile.PE(str(ROOT/"runtime/ArcaneLocal.exe")).get_memory_mapped_image()
        for start,end in ((0x4c1990,0x4c25cc),(0x4c02c0,0x4c0ddf)):
            self.assertEqual(current[start-0x400000:end-0x400000],
                             original[start-0x400000:end-0x400000])

class RuntimeConfigTests(unittest.TestCase):
    def test_first_prepare_and_reprepare_keep_custom_config_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root=Path(folder);source=root/"source";source.mkdir()
            runtime=root/"runtime"
            for name in prepare.ASSET_DIRS:(source/name).mkdir()
            for name in ("Main.exe","Arcane.res"):(source/name).write_bytes(b"fixture")
            original=b"account old\r\nsound 0\r\nhotkey 1 0 0 49\r\n"
            (source/"Arcane.cfg").write_bytes(original)
            wrapper=root/"ddraw.dll";wrapper.write_bytes(b"fixture")
            stack.enter_context(patch.multiple(prepare,ROOT=root,SOURCE=source,RUNTIME=runtime))
            stack.enter_context(patch.object(prepare,"build_client",return_value=(b"image",{})))
            stack.enter_context(patch.object(prepare,"verify_windows_image_bytes"))
            stack.enter_context(patch.object(prepare,"apply_settings"))
            stack.enter_context(redirect_stdout(io.StringIO()))
            args=["--source",str(source),"--wrapper",str(wrapper)]
            self.assertEqual(prepare.main(args+["--check"]),0)
            self.assertFalse(runtime.exists())
            self.assertEqual(prepare.main(args),0)
            self.assertEqual((runtime/"Arcane.cfg").read_bytes(),original.replace(b"account old",b"account local"))
            custom=b"account local\r\nsound 1\r\nhotkey 1040 0 0 81\r\nhotkey 1241 1 0 87\r\n;"+ "개인 설정".encode("cp949")
            cfg=runtime/"Arcane.cfg";cfg.write_bytes(custom);before=cfg.stat().st_mtime_ns
            self.assertEqual(prepare.main(args),0)
            self.assertEqual(cfg.read_bytes(),custom)
            self.assertEqual(cfg.stat().st_mtime_ns,before)
            self.assertEqual((source/"Arcane.cfg").read_bytes(),original)

if __name__=="__main__":unittest.main()
