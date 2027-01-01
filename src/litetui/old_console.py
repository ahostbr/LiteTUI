"""The old Windows console window (conhost): its usual font has no rounded corners, so borders come out as boxes."""
from __future__ import annotations

import os

BORDERS = "This old console window draws some borders as boxes. In Windows Terminal they look right."


def in_use() -> bool:
    """True only for a console window of its own; a terminal that hosts us (Windows Terminal, VS Code) has
    a stand-in window of another class."""
    if os.name != "nt":
        return False
    import ctypes

    kernel32, user32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    kernel32.GetConsoleWindow.restype = ctypes.c_void_p
    window = kernel32.GetConsoleWindow()
    if not window:
        return False
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(ctypes.c_void_p(window), name, len(name))
    return name.value == "ConsoleWindowClass"
