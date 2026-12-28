"""Where LiteTUI keeps a person's conversations, memory and settings when nobody says otherwise.

A source checkout keeps them in the checkout, as always. An installed copy keeps them in the user's
own folder, `~/.litetui`. Up to 2.0.0 an installed copy counted three folders up as well and landed in
the Python environment's `Lib` folder: a new environment or an uninstall took everything with it.
`bring_over()` copies what lies there into the user's folder at the next start. The old copy stays.

This module imports nothing of LiteTUI: it runs before `litetui.paths` may be imported (cli.py,
litebench_mode.py).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

#: The checkout, or for an installed copy the environment's `Lib` folder.
PACKAGE_ROOT = Path(__file__).resolve().parents[2]

#: What a person would miss. Everything else there (logs, leases, caches, engine files) is made again.
FILES = ("settings.json", "jobs.json", "background-tasks.json", "hooks.json", "egress_blocklist.json",
         "mcp.json", ".mcp.json", ".litetui-data.json", ".codex_installation_id")
#: Of these, each entry the user's folder does not have yet: two old environments can both be brought over.
FOLDERS = (".agents", ".convos", "skills", "memory", "artifacts", "recordings", "output")
RECEIPT = ".brought-over.json"
#: What this start had to say about the copy. The window shows it too (app.py on_mount).
said: str | None = None
#: From here on the copy takes long enough to be said before it starts.
LARGE = 200 * 1024 * 1024
_NOT_COPIED = shutil.ignore_patterns("*.lock", "*.lease", "*.tmp")


def is_checkout() -> bool:
    return (PACKAGE_ROOT / "pyproject.toml").is_file()


def user_data_home() -> Path:
    return Path.home() / ".litetui"


def _receipt(home: Path) -> dict:
    try:
        done = json.loads((home / RECEIPT).read_text(encoding="utf-8"))
        return done if isinstance(done, dict) else {}
    except (OSError, ValueError):
        return {}


def _copy(source: Path, target: Path) -> None:
    """Whole or not at all: under another name first, then renamed."""
    part = target.with_name(f"{target.name}.{os.getpid()}.part")
    if source.is_dir():
        shutil.copytree(source, part, ignore=_NOT_COPIED)
    else:
        shutil.copy2(source, part)
    try:
        os.rename(part, target)
    except FileExistsError:  # another LiteTUI, started at the same moment, was faster
        shutil.rmtree(part) if part.is_dir() else part.unlink()


def _size(source: Path) -> int:
    files = [source] if source.is_file() else [p for p in source.rglob("*") if p.is_file()]
    return sum(p.stat().st_size for p in files)


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def bring_over(old: Path | None = None, home: Path | None = None) -> str | None:
    """Copies a person's data from the old place once. Returns what to tell them, or None.

    Nothing is deleted and nothing in the user's folder is replaced. Stopped half way, the next start
    goes on where it stopped: the receipt is written last.
    """
    if old is None and is_checkout():
        return None
    old, home = old or PACKAGE_ROOT, home or user_data_home()
    wanted = [old / name for name in FILES if (old / name).is_file()]
    for name in FOLDERS:
        if (old / name).is_dir():
            wanted += [p for p in sorted((old / name).iterdir()) if not p.name.endswith((".lock", ".lease", ".tmp")) and p.name != "index.json"]
    receipt = _receipt(home)
    if not wanted or str(old) in receipt:
        return None
    copied, there = [], []
    size = sum(_size(source) for source in wanted if not (home / source.relative_to(old)).exists())
    if size >= LARGE:
        _say(f"LiteTUI is copying your conversations, memory and settings ({size / 2**20:,.0f} MB) from {old} "
             f"to {home}. This happens once; please wait.")
    for source in wanted:
        name = source.relative_to(old)
        target = home / name
        if target.exists():
            there.append(name.as_posix())
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy(source, target)
        copied.append(name.as_posix())
    receipt[str(old)] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "copied": copied, "already_there": there}
    part = home / f"{RECEIPT}.{os.getpid()}.part"
    part.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    os.replace(part, home / RECEIPT)
    if not copied:
        return None
    return (f"LiteTUI now keeps your conversations, memory and settings in {home}. "
            f"They were copied from {old}; the old copy is still there.")


def bring_over_at_start() -> None:
    """A failed copy never keeps LiteTUI from starting; the next start tries again."""
    global said
    try:
        said = bring_over()
    except OSError as exc:
        said = f"LiteTUI could not copy all of your earlier data from {PACKAGE_ROOT}: {exc}. It tries again at the next start."
    if said:
        _say(said)
