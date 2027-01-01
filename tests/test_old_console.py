"""The hint about borders shows in the old console window only."""
import ctypes
import os
from types import SimpleNamespace

import pytest

from litetui import old_console

pytestmark = pytest.mark.skipif(os.name != "nt", reason="a Windows console matter")


@pytest.mark.parametrize("window,classname,old", [(0, "", False), (7, "ConsoleWindowClass", True),
                                                  (7, "PseudoConsoleWindow", False)])
def test_only_a_console_window_of_its_own_counts(monkeypatch, window, classname, old):
    def get_class(handle, buffer, size):
        buffer.value = classname

    def dll(name):
        return SimpleNamespace(GetConsoleWindow=_Fn(window), GetClassNameW=get_class)

    monkeypatch.setattr(ctypes, "WinDLL", dll)
    assert old_console.in_use() is old


class _Fn:
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self.value
