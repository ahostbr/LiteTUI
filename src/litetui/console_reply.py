"""A terminal reply read on Windows must end: a console event is not always a character.

textual-image asks the terminal a question at start (cell size, sixel support) and reads
the answer from the console. On Windows its reader waits for the console input handle,
then reads a character. That handle is also signalled by focus, resize, mouse, key-up and
Shift events, none of which holds a character, so the read blocks until a key is pressed
and LiteTUI stays blank. This module replaces that reader with one that skips those
events and honours the timeout.
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any

_WAIT_OBJECT_0 = 0x00000000
_INFINITE = 0xFFFFFFFF
_KEY_EVENT = 0x0001
_RECORD_SIZE = 20  # INPUT_RECORD
_KERNEL32: Any = None


def _is_char(raw: bytes) -> bool:
    """True if an INPUT_RECORD is a key press that carries a character."""
    event_type = int.from_bytes(raw[0:2], "little")
    key_down = int.from_bytes(raw[4:8], "little")
    char = int.from_bytes(raw[14:16], "little")
    return event_type == _KEY_EVENT and key_down != 0 and char != 0


def _peek_is_char(k32: Any, handle: int, record: Any, count: Any) -> bool:
    """Peek the next queued record (no removal): True if it is a character."""
    import ctypes

    if not k32.PeekConsoleInputW(handle, record, 1, ctypes.byref(count)):
        raise TimeoutError("stdin is not a console")
    return count.value == 1 and _is_char(record.raw)


def _kernel32() -> Any:
    """Our own kernel32 handle, with prototypes set. Windows only; built on first use."""
    global _KERNEL32
    if _KERNEL32 is None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.PeekConsoleInputW.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        k32.PeekConsoleInputW.restype = wintypes.BOOL
        k32.ReadConsoleInputW.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        k32.ReadConsoleInputW.restype = wintypes.BOOL
        _KERNEL32 = k32
    return _KERNEL32


def read_with_deadline(fd: int, length: int, timeout: float | None = None) -> str:
    """Read the console's next character, skipping events that carry none.

    ``timeout=None`` waits without limit. Otherwise the whole call, including any
    run of characterless events, ends with ``TimeoutError`` once the deadline passes.
    """
    import ctypes
    from ctypes import wintypes

    import msvcrt  # Windows only: keep it out of module import so Linux/macOS can load this file

    k32 = _kernel32()
    handle = msvcrt.get_osfhandle(fd)  # type: ignore[attr-defined]
    deadline = None if timeout is None else time.monotonic() + timeout
    record = ctypes.create_string_buffer(_RECORD_SIZE)
    count = wintypes.DWORD()

    def expired() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    while True:
        if deadline is None:
            wait_ms = _INFINITE
        else:
            wait_ms = int(max(0.0, deadline - time.monotonic()) * 1000)
        if k32.WaitForSingleObject(handle, wait_ms) != _WAIT_OBJECT_0:
            raise TimeoutError("console input: no event before the deadline")

        if _peek_is_char(k32, handle, record, count):
            return os.read(fd, length).decode(errors="replace")
        if count.value:
            # Not a character: drop this one event.
            k32.ReadConsoleInputW(handle, record, 1, ctypes.byref(count))
        # Out of time: only a character already waiting may still be returned.
        # Without this a steady stream of characterless events never ends the read.
        if expired() and not _peek_is_char(k32, handle, record, count):
            raise TimeoutError("console input: deadline passed with no character")


def use_real_deadline() -> bool:
    """Make textual-image's terminal reads honour their timeout on Windows. Idempotent.

    Other platforms keep the library's own reader. False: the library no longer has the reader
    this replaces (another version), so the caller must not ask the terminal anything.
    """
    if sys.platform != "win32":
        return True
    try:
        import textual_image._terminal as terminal
    except Exception:
        return False
    if not callable(getattr(terminal, "read", None)):
        return False
    terminal.read = read_with_deadline
    return True
