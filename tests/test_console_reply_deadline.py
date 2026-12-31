"""The start may never hang on a terminal's answer (Windows).

At start the image backend asks the terminal a few questions and gives each answer
0.1 s. On Windows textual-image waited for the console handle and then read a
character. The handle is also signalled by a focus change, a resize, a mouse move or a
key being let go, and none of those holds a character: the read then blocked until
somebody pressed a key, with nothing on screen.

Each case runs in its own hidden console: the fault only exists on a real one.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

WINDOWS_CONSOLE = pytest.mark.skipif(sys.platform != "win32", reason="Windows console input")

SRC = Path(__file__).resolve().parents[1] / "src"

CHILD = r'''
import ctypes, os, sys, threading, time
from ctypes import wintypes

sys.path.insert(0, sys.argv[1])
out, case = sys.argv[2], sys.argv[3]

def finish(text):
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    os._exit(0)

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.GetStdHandle.restype = wintypes.HANDLE
k32.WriteConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                   ctypes.POINTER(wintypes.DWORD)]
STDIN = k32.GetStdHandle(-10 & 0xFFFFFFFF)

def record(kind, *words):
    """One 20-byte INPUT_RECORD: the kind, then the event as 16-bit words from offset 4."""
    raw = (ctypes.c_uint16 * 10)()
    raw[0] = kind
    for i, word in enumerate(words):
        raw[2 + i] = word
    return raw

def key(char, down):
    # bKeyDown (dword), wRepeatCount, wVirtualKeyCode, wVirtualScanCode, uChar, state (dword)
    return record(0x0001, down, 0, 1, 0x41, 0, ord(char) if char else 0, 0, 0)

EVENTS = {
    "nothing": [],
    "focus": [record(0x0010, 1, 0)],
    "resize": [record(0x0004, 120, 40)],
    "key_up": [key("a", 0)],
    "shift_down": [key("", 1)],
    "answer": [key(c, 1) for c in "\x1b[?4;6c"],
    "answer_after_focus": [record(0x0010, 1, 0)] + [key(c, 1) for c in "\x1b[?4;6c"],
}

def inject():
    time.sleep(0.03)
    n = wintypes.DWORD()
    if case == "event_stream":
        # Characterless events without a pause for about 2 s.
        focus = record(0x0010, 1, 0)
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            k32.WriteConsoleInputW(STDIN, ctypes.byref(focus), 1, ctypes.byref(n))
        return
    for rec in EVENTS[case]:
        if not k32.WriteConsoleInputW(STDIN, ctypes.byref(rec), 1, ctypes.byref(n)) or n.value != 1:
            finish("INJECT FAILED %d" % ctypes.get_last_error())

def watchdog():
    time.sleep(4)
    finish("HANG")

import textual_image._terminal as terminal
if "--unpatched" not in sys.argv:
    from litetui.console_reply import use_real_deadline
    use_real_deadline()

threading.Thread(target=watchdog, daemon=True).start()
threading.Thread(target=inject, daemon=True).start()
started = time.monotonic()
try:
    with terminal.capture_terminal_response("\x1b[?", "c", 0.3) as resp:
        pass
except TimeoutError:
    with open(out + ".elapsed", "w", encoding="utf-8") as f:
        f.write("%.3f" % (time.monotonic() - started))
    finish("TIMEOUT")
except BaseException as exc:
    finish("%s: %s" % (type(exc).__name__, exc))
finish("ANSWER " + repr(resp.sequence))
'''


def _run(tmp_path: Path, case: str, *extra: str) -> str:
    child, out = tmp_path / "child.py", tmp_path / "result.txt"
    child.write_text(CHILD, encoding="utf-8")
    info = subprocess.STARTUPINFO()
    info.dwFlags = subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    subprocess.run([sys.executable, str(child), str(SRC), str(out), case, *extra], timeout=30,
                   creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=info, check=False)
    return out.read_text(encoding="utf-8")


@WINDOWS_CONSOLE
@pytest.mark.parametrize("case", ["nothing", "focus", "resize", "key_up", "shift_down"])
def test_an_event_without_a_character_ends_in_a_timeout(tmp_path, case):
    assert _run(tmp_path, case) == "TIMEOUT"


@WINDOWS_CONSOLE
def test_a_stream_of_characterless_events_ends_in_time(tmp_path):
    assert _run(tmp_path, "event_stream") == "TIMEOUT"
    elapsed = float((tmp_path / "result.txt.elapsed").read_text(encoding="utf-8"))
    assert elapsed < 1.0, f"timeout of 0.3 s took {elapsed:.3f} s while events kept arriving"


@WINDOWS_CONSOLE
@pytest.mark.parametrize("case", ["answer", "answer_after_focus"])
def test_a_real_answer_is_still_read(tmp_path, case):
    assert _run(tmp_path, case) == "ANSWER '\\x1b[?4;6c'"


def test_console_reply_imports_without_msvcrt():
    # Linux/macOS have no msvcrt; the module must still import and the hook must do nothing.
    code = (
        "import sys\n"
        "sys.modules['msvcrt'] = None\n"
        "sys.platform = 'linux'\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "from litetui.console_reply import use_real_deadline\n"
        "use_real_deadline()\n"
        "print('IMPORTED')\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "IMPORTED"

@WINDOWS_CONSOLE
def test_a_textual_image_without_that_reader_is_asked_nothing(monkeypatch):
    import textual_image._terminal as terminal
    from textual_image import widget

    from litetui import image_viewer
    from litetui.console_reply import use_real_deadline

    cache = terminal.get_cell_size.__dict__
    monkeypatch.setitem(cache, "_result", terminal.CellSize(10, 20))  # restore whatever was there
    monkeypatch.delattr(terminal, "read")
    monkeypatch.setattr(image_viewer, "_IMAGE_WIDGET_CLS", None)
    monkeypatch.setattr(image_viewer, "_BACKEND_INFO", {})
    monkeypatch.setattr(image_viewer, "_log_backend_init", lambda: None)
    monkeypatch.setattr(image_viewer, "_probe_sixel_da1", lambda: pytest.fail("the terminal was asked"))
    assert use_real_deadline() is False
    assert image_viewer.init_image_backend() is widget.HalfcellImage
