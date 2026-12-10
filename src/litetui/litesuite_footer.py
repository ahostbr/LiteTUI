"""Hand LiteTUI's footer to LiteSuite when LiteTUI runs inside a LiteSuite terminal.

Ryan 2026-12-10: "can litetui detect when its running in litesuite ? and then hide its
bottom footer ? displaying the data instead" -- form pick: "Into LiteSuite's footer".

Detection is LITESUITE_LEAF_ID, which LiteSuite's PTY layer sets on every terminal it
spawns (pty-handlers.ts). LITETUI_OWN_FOOTER=1 keeps LiteTUI's own footer anyway.

The status travels in-band as an iTerm2-style user variable,
``ESC ] 1337 ; SetUserVar=litetui_status=<base64 json> BEL``. Terminals that do not know
OSC 1337 drop it silently; LiteSuite's xterm registers a handler and draws the lines on
its own footer row. An EMPTY value clears it (sent when LiteTUI exits).
"""
from __future__ import annotations

import base64
import json
import os

LEAF_ENV = "LITESUITE_LEAF_ID"
OPT_OUT_ENV = "LITETUI_OWN_FOOTER"
USER_VAR = "litetui_status"


def hosted() -> bool:
    """True inside a LiteSuite terminal, unless the user asked for LiteTUI's own footer."""
    return bool(os.environ.get(LEAF_ENV)) and os.environ.get(OPT_OUT_ENV) != "1"


def runs(text, console) -> list[list]:
    """A Rich Text as [text, "#rrggbb" | None, bold] runs, adjacent equal styles merged."""
    out: list[list] = []
    for seg in text.render(console, end=""):
        if not seg.text:
            continue
        style = seg.style
        color = None
        if style is not None and style.color is not None and not style.color.is_default:
            color = style.color.get_truecolor().hex
        bold = bool(style is not None and style.bold)
        if out and out[-1][1] == color and out[-1][2] == bold:
            out[-1][0] += seg.text
        else:
            out.append([seg.text, color, bold])
    return out


def sequence(payload: dict | None) -> str:
    """The OSC 1337 SetUserVar sequence for a payload; None clears the status."""
    value = ""
    if payload is not None:
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        value = base64.b64encode(raw).decode("ascii")
    return f"\x1b]1337;SetUserVar={USER_VAR}={value}\x07"
