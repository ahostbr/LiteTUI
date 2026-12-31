"""The window goes, the process goes.

Windows ends a program when its window is closed. It does not when the console host itself dies (a terminal
crash): the program stays, with no window, until somebody kills it (seen 2026-12-30). Every console call fails
from then on, which is what is watched here.
"""
from __future__ import annotations

import os
import sys
import threading
import time

EVERY_S = 2.0
#: What a closing app gets to save and leave on its own before the process is ended.
GRACE_S = 5.0


def _console_probe():
    """A function saying whether this process's console is still there, or None where there is nothing to watch."""
    if sys.platform != "win32":
        return None  # elsewhere a lost terminal hangs the program up by itself
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32")
    k32.GetStdHandle.restype = wintypes.HANDLE
    k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    handle = k32.GetStdHandle(-10)  # standard input

    def alive() -> bool:
        mode = wintypes.DWORD()
        return bool(k32.GetConsoleMode(handle, ctypes.byref(mode)))

    return alive


def start(app, *, alive=None, end=os._exit, every: float = EVERY_S, grace: float = GRACE_S):
    """Watch the console `app` was started in. None when there is none to lose (piped, rpc, not Windows)."""
    alive = alive or _console_probe()
    if alive is None or not alive():
        return None

    def close() -> None:
        try:
            app.call_from_thread(app.exit)  # the ordinary way out: saves and stops what it started
        except Exception:  # noqa: BLE001 - an app that cannot be asked is ended below
            pass

    def watch() -> None:
        misses = 0
        while misses < 2:  # one failed call alone proves nothing
            time.sleep(every)
            misses = 0 if alive() else misses + 1
        threading.Thread(target=close, daemon=True, name="console-close").start()
        time.sleep(grace)
        end(0)  # still here: the screen it writes to is gone and it cannot finish

    thread = threading.Thread(target=watch, daemon=True, name="console-watch")
    thread.start()
    return thread
