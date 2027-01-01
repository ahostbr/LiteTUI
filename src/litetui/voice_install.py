"""The optional voice packages live in a folder of LiteTUI's own, in its data folder.

Nothing is ever installed into the person's Python: a package another program there uses must not move
(Sentinel 57784383). Only the voice features look in this folder, and one button removes it.
"""
import importlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

from litetui import optional_python, paths

#: What one press fetches and what it takes on disk, in MB (measured, data/voice-*.lock.txt, Windows).
SIZES_MB = {'voice-edge': (1, 4), 'voice-stt': (92, 274)}


def folder() -> Path:
    return paths.data_root() / 'voice-packages'


def interpreter() -> Path:
    return folder() / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def resolve(*modules):
    """The Python a voice feature runs in: LiteTUI's own voice folder, else one that already has the packages."""
    own = interpreter()
    if own.is_file() and optional_python.supports(str(own), modules):
        return str(own)
    return optional_python.resolve(*modules)


def locked(name):
    """The installer's arguments for one of our own pinned lists (data/<name>.lock.txt): exactly those versions,
    every file checked by its sha256, and no source package (whose setup would run as part of the install)."""
    return ['--require-hashes', '--only-binary', ':all:', '-r', str(Path(__file__).parent / 'data' / f'{name}.lock.txt')]


def install_commands(name):
    from uv import find_uv_bin  # uv is a dependency of LiteTUI

    uv = find_uv_bin()
    make = [] if interpreter().is_file() else [
        [uv, 'venv', str(folder()), '--clear', '--python', getattr(sys, '_base_executable', None) or sys.executable]]
    return make + [[uv, 'pip', 'install', '--python', str(interpreter())] + locked(name)]


#: Microsoft's C++ runtime (NOTICE.txt beside it). ctranslate2 and onnxruntime need it, Windows does not bring it
#: and their wheels do not either; installing it for a whole PC asks for administrator rights.
RUNTIME = Path(__file__).parent / 'data' / 'vcruntime'
#: Read by the voice folder's Python at every start, before any package. A runtime installed on the PC wins.
RUNTIME_PTH = (r"""import sys; exec("import ctypes, os\nfor n in ('msvcp140.dll', 'msvcp140_1.dll'):\n """
               r"""try: ctypes.WinDLL(n)\n except OSError: ctypes.WinDLL(os.path.join(sys.prefix, 'vcruntime', n))")""" + "\n")


def bring_runtime():
    """Put the runtime into the voice folder, so that nobody has to install or click anything."""
    if os.name != 'nt':
        return
    shutil.copytree(RUNTIME, folder() / 'vcruntime', dirs_exist_ok=True)
    site = folder() / 'Lib' / 'site-packages'
    site.mkdir(parents=True, exist_ok=True)
    (site / 'litetui-vcruntime.pth').write_text(RUNTIME_PTH, encoding='utf-8')


def install(name, timeout):
    """Fetch one list into the voice folder; CalledProcessError says what the installer said."""
    from litetui import ttyguard

    for command in install_commands(name):
        done = ttyguard.run(command, timeout=timeout)
        if done.returncode:
            raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout, done.stderr)
    bring_runtime()
    optional_python.invalidate()


def installed_mb() -> int:
    """What the voice folder takes on this PC now; 0 when there is none."""
    return round(sum(f.stat().st_size for f in folder().rglob('*') if f.is_file()) / 1e6) if folder().is_dir() else 0


def remove() -> str:
    from litetui import voice_backend

    voice_backend.stop()  # a clip that is playing holds the folder's files
    size = installed_mb()
    if not size:
        return 'There is no voice folder of LiteTUI to remove.'
    try:
        shutil.rmtree(folder())
    except OSError as exc:
        return f'Could not remove {folder()}: {exc}'
    finally:
        optional_python.invalidate()
    return f'Removed the voice packages ({size} MB).'


def edge_available():
    from litetui.voice_backend import available_engines

    optional_python.invalidate()
    importlib.invalidate_caches()
    return 'edge' in available_engines()


def install_edge():
    if edge_available():
        return 'Edge support already installed — pick edge and Test.'
    try:
        install('voice-edge', timeout=240)
        if not edge_available():
            return 'Edge install finished but the packages are not importable.'
        return f'Edge support installed in {folder()} — pick edge and Test.'
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr or exc.stdout or str(exc)
        if isinstance(detail, bytes):
            detail = detail.decode('utf-8', errors='replace')
        return 'Edge install failed: ' + ' '.join(detail.split())[-1200:]
    except Exception as exc:
        return f'Edge install failed: {type(exc).__name__}: {exc}'
