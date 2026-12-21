"""The ONE resolver for a path a file tool acts on (T1488).

On Windows `Path("/c/Projects/x").is_absolute()` is False, so a tool that joined it onto the cwd
wrote `C:\\c\\Projects\\x` (creating the folders) while the deny floor judged the translated
`C:\\Projects\\x`: the guard and the tool acted on different paths. The write, read, edit, grep,
delete and shell-cwd tools, and the policy that classifies their targets, all resolve here, so the
file a tool touches is the file the guard judged.

The Git Bash drive spelling is the deny floor's own (`deny_floor._MSYS`, the pattern its `_resolve`
translates with). deny_floor.py is a byte-for-byte mirror of liteharness's canonical copy, so this
sits beside it instead of inside it.
"""
from __future__ import annotations

import os
from pathlib import Path

from litetui import deny_floor


def msys_drive_path(text: str) -> str:
    """Git Bash's `/c/dir` as the Windows path `c:/dir`; any other text is returned as is.

    The drive letter keeps the case it was typed in, as in the deny floor's `_resolve`.
    """
    msys = deny_floor._MSYS.match(text)
    if os.name == "nt" and msys:
        return f"{msys.group(1)}:/{(msys.group(2) or '/').lstrip('/')}"
    return text


def resolve_tool_path(raw: object, base: Path | None = None) -> Path:
    """The path a file tool acts on: Git Bash drive spellings and `~` expanded, a relative path
    joined onto `base` (default: the cwd). Not resolved on disk, so it can name a file that does
    not exist yet.
    """
    p = Path(msys_drive_path(str(raw or ""))).expanduser()
    if not p.is_absolute():
        p = (base if base is not None else Path.cwd()) / p
    return p
