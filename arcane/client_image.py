"""Windows loader-format checks without starting or executing the game."""
import ctypes
import os
from pathlib import Path
import tempfile


def verify_windows_image(path):
    """Require a Windows-recognized x86 executable; a no-op on other hosts.

    GetBinaryTypeW only inspects the image. It does not create a process, run
    an entry point or load the game's dependencies. This is a format check,
    not a claim that rendering or gameplay has been tested.
    """
    if os.name != 'nt':
        return
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetBinaryTypeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.GetBinaryTypeW.restype = ctypes.c_int
    kind = ctypes.c_ulong()
    if not kernel.GetBinaryTypeW(str(Path(path).resolve()), ctypes.byref(kind)):
        error = ctypes.WinError(ctypes.get_last_error())
        raise RuntimeError(
            f'Windows rejected the client executable: {error}. '
            'Rebuild it with python tools/prepare_runtime.py before starting the game.'
        ) from error
    if kind.value != 0:  # SCS_32BIT_BINARY: the original client is x86.
        raise RuntimeError(f'Expected a Windows x86 client executable; binary type={kind.value}')


def verify_windows_image_bytes(data):
    """Check a prepared candidate before replacing any installed runtime files."""
    if os.name != 'nt':
        return
    with tempfile.TemporaryDirectory(prefix='arcane-image-check-') as directory:
        candidate = Path(directory) / 'ArcaneLocal.exe'
        candidate.write_bytes(data)
        verify_windows_image(candidate)
