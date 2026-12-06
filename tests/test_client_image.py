"""Check the real Windows loader boundary without ever executing the client."""
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from arcane import client_sell_patch as sell
from arcane.client_image import verify_windows_image_bytes
import prepare_runtime


class ImagePreparationTests(unittest.TestCase):
    def test_format_failure_preserves_runtime_and_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, runtime = root/'original', root/'runtime'
            source.mkdir()
            runtime.mkdir()
            for name in prepare_runtime.ASSET_DIRS:
                (source/name).mkdir()
            for name in ('Main.exe', 'Arcane.cfg', 'Arcane.res'):
                (source/name).write_bytes(b'preserved original')
            wrapper = root/'ddraw.dll'
            wrapper.write_bytes(b'wrapper fixture')
            installed = runtime/'ArcaneLocal.exe'
            installed.write_bytes(b'preserved runtime')
            with patch.object(prepare_runtime, 'RUNTIME', runtime), \
                    patch.object(prepare_runtime, 'SOURCE', source), \
                    patch.object(prepare_runtime, 'build_client', return_value=(b'bad image', {})), \
                    patch.object(prepare_runtime, 'verify_windows_image_bytes',
                                 side_effect=RuntimeError('Windows rejected image 193')) as verify:
                with self.assertRaisesRegex(RuntimeError, '193'):
                    prepare_runtime.main(['--source', str(source), '--wrapper', str(wrapper)])
            verify.assert_called_once_with(b'bad image')
            self.assertEqual(installed.read_bytes(), b'preserved runtime')
            self.assertEqual((source/'Main.exe').read_bytes(), b'preserved original')
            self.assertEqual(list(runtime.iterdir()), [installed])


class ClientImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = prepare_runtime.SOURCE/'Main.exe'
        if not path.is_file():
            raise unittest.SkipTest('preserved original client required')
        cls.original = path.read_bytes()

    def test_all_supported_stages_have_contiguous_virtual_sections(self):
        for level in range(11):
            with self.subTest(level=level):
                data, _ = prepare_runtime.build_client(
                    self.original, *(level >= n for n in range(1, 11)))
                pe = struct.unpack_from('<I', data, 0x3c)[0]
                count = struct.unpack_from('<H', data, pe+6)[0]
                optional = pe+24
                table = optional+struct.unpack_from('<H', data, pe+20)[0]
                alignment = struct.unpack_from('<I', data, optional+32)[0]
                end = alignment
                for i in range(count):
                    virtual_size, rva, raw_size = struct.unpack_from('<III', data, table+i*40+8)
                    self.assertEqual(rva, end)
                    mapped_size = ((virtual_size+alignment-1)//alignment)*alignment
                    self.assertLessEqual(raw_size, mapped_size)
                    end = rva+mapped_size
                self.assertEqual(end, struct.unpack_from('<I', data, optional+56)[0])

    @unittest.skipUnless(os.name == 'nt', 'requires Windows image loader')
    def test_windows_accepts_original_and_all_supported_stages(self):
        verify_windows_image_bytes(self.original)
        for level in range(11):
            with self.subTest(level=level):
                data, _ = prepare_runtime.build_client(
                    self.original, *(level >= n for n in range(1, 11)))
                verify_windows_image_bytes(data)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows image loader')
    def test_truncated_sale_section_reproduces_winerror_193(self):
        for level in (4, 8):
            with self.subTest(level=level):
                data, _ = prepare_runtime.build_client(
                    self.original, *(level >= n for n in range(1, 10)))
                bad = bytearray(data)
                # Reintroduce the historical layout defect in today's code.
                # Sale guards may evolve; raw bytes exceeding the section's
                # aligned virtual size remain the Windows loader violation.
                struct.pack_into('<I', bad, sell.SECTION_HEADER+8, len(sell.sell_code()[0]))
                pe = struct.unpack_from('<I', bad, 0x3c)[0]
                alignment = struct.unpack_from('<I', bad, pe+24+32)[0]
                virtual_size, _, raw_size = struct.unpack_from('<III', bad, sell.SECTION_HEADER+8)
                self.assertGreater(raw_size, ((virtual_size+alignment-1)//alignment)*alignment)
                with self.assertRaisesRegex(RuntimeError, '193'):
                    verify_windows_image_bytes(bad)


if __name__ == '__main__':
    unittest.main()
