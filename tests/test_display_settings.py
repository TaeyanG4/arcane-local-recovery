"""Display persistence and scaling invariants; never start the game."""
import configparser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from arcane.display_settings import (DEFAULTS, RESOLUTIONS, SettingsWindow, apply_settings,
                              load_settings, render_ini, save_settings)


class DisplayTests(unittest.TestCase):
    def test_every_mode_preserves_aspect_and_scales_mouse_with_image(self):
        for w,h in RESOLUTIONS:
            for mode in ('windowed','borderless'):
                settings=dict(version=1,width=w,height=h,mode=mode)
                ini=configparser.ConfigParser(); ini.read_string(render_ini(settings))
                d=ini['ddraw']; scaled=mode=='borderless' or w!=800
                self.assertEqual((d.getint('width'),d.getint('height')),(w,h))
                self.assertTrue(d.getboolean('maintas')); self.assertTrue(d.getboolean('adjmouse'))
                self.assertEqual(d.getboolean('fullscreen'),mode=='borderless')
                self.assertEqual(d.getboolean('devmode'),not scaled)
                self.assertEqual(d.getint('fixchilds'),0 if scaled else 1)

    def test_saved_settings_apply_and_invalid_input_preserves_previous_files(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.json'; runtime=Path(folder)/'runtime'
            self.assertEqual(load_settings(path),DEFAULTS)
            desired=dict(version=1,width=1280,height=960,mode='windowed')
            save_settings(desired,path); apply_settings(path,runtime)
            self.assertEqual(load_settings(path),desired)
            ini=(runtime/'ddraw.ini').read_text()
            for invalid in (dict(desired,width=1920),dict(desired,mode='bad'),dict(desired,version=8)):
                with self.assertRaises(ValueError):save_settings(invalid,path)
                self.assertEqual(load_settings(path),desired)
            path.write_text('{broken',encoding='utf-8')
            with self.assertRaises(ValueError):apply_settings(path,runtime)
            self.assertEqual((runtime/'ddraw.ini').read_text(),ini)

    def test_settings_window_save_reload_and_reset(self):
        import tkinter as tk
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.json'
            root=tk.Tk(); root.withdraw()
            try:
                panel=SettingsWindow(root,path)
                panel.resolution.set('1280 × 960'); panel.mode.set('borderless'); panel.update_mode()
                self.assertEqual(str(panel.size_box.cget('state')),'disabled')
                with patch.object(root,'destroy'):panel.save()
                self.assertEqual(load_settings(path),dict(version=1,width=1280,height=960,mode='borderless'))
                panel.set_values(DEFAULTS)
                self.assertEqual(str(panel.size_box.cget('state')),'readonly')
                self.assertEqual(panel.values(),DEFAULTS)
            finally:root.destroy()


if __name__=='__main__':unittest.main(verbosity=2)
