"""Path settings: the system's own "Choose folder" / "Choose file" dialog, and one sentence when a choice is
wrong (Ryan 2026-12-30: no app without a folder picker). Which field is which is `settings_ui_model.PATH_FIELDS`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from litetui import ttyguard
from litetui.settings_ui_model import PATH_FIELDS

#: Fields that hold several paths, separated by commas: a choice is added.
LISTS = frozenset({"llama_models_dirs", "skill_roots"})
_SUFFIX = {"ninfer_artifact": ".ninfer", "basalt_config": ".basalt", "strata_config": ".json",
           "xolotl_config": ".json", "strata_expert_profile": ".bin", "strata_native": ".gguf",
           "strata_ple_gguf": ".gguf", "strata_embd_gguf": ".gguf", "strata_native_head_gguf": ".gguf"}
#: Folders the engine makes itself when they are missing.
_MADE_WHEN_NEEDED = frozenset({"slot_persist_dir", "strata_slot_save_path"})
_PROGRAM = {"llama_executable": "llama-server", "ninfer_executable": "ninfer-serve", "claude_executable": "claude"}
NO_DIALOG = "This Python has no file dialog (tkinter): type or paste the path."

# Its own process: a Tk window never shares this terminal program's threads.
_DIALOG = r'''
import sys
try:
    import tkinter
    from tkinter import filedialog
    root = tkinter.Tk()
except Exception:
    sys.exit(3)
root.withdraw()
root.attributes("-topmost", True)
kind, start, title = sys.argv[1:4]
ask = filedialog.askdirectory if kind == "folder" else filedialog.askopenfilename
sys.stdout.buffer.write((ask(parent=root, initialdir=start, title=title) or "").encode("utf-8"))
'''


class NoDialog(Exception):
    pass


def clean(value: str) -> str:
    """A path as typed, pasted or dropped on the terminal (which quotes a name with spaces)."""
    value = value.strip()
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'" else value


def _items(name: str, value: str) -> list[str]:
    return [clean(v) for v in (value.split(",") if name in LISTS else [value]) if clean(v)]


def start_folder(name: str, value: str) -> str:
    """Where the dialog opens: at the current value, or the nearest folder that exists."""
    items = _items(name, value)
    path = Path(items[-1]).expanduser() if items else Path.home()
    return str(next((p for p in (path, *path.parents) if p.is_dir()), Path.home()))


def choose(name: str, value: str, title: str) -> str | None:
    """Blocking (run it in a thread). The chosen path, or None when the dialog was closed."""
    process = ttyguard.popen([sys.executable, "-c", _DIALOG, PATH_FIELDS[name], start_folder(name, value), title],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    out, _ = process.communicate()
    if process.returncode != 0:
        raise NoDialog(NO_DIALOG)
    chosen = (out or "").strip()    # ttyguard.popen hands text over, already read as utf-8
    if not chosen:
        return None
    chosen = os.path.normpath(chosen)
    if name not in LISTS:
        return chosen
    items = _items(name, value)
    return ",".join(items if chosen in items else [*items, chosen])


def problem(name: str, value: str) -> str:
    """What is missing at the chosen path, in one sentence; empty when nothing is."""
    for item in _items(name, value):
        path = Path(item).expanduser()
        if PATH_FIELDS[name] == "file":
            if not path.is_file():
                return f"There is no file at {item}."
            suffix, program = _SUFFIX.get(name), _PROGRAM.get(name)
            if suffix and path.suffix.lower() != suffix:
                return f"That is not a {suffix} file."
            if program and path.stem.lower() != program:
                return f"That is not {program}: the file is called {path.name}."
        elif not path.is_dir() and name not in _MADE_WHEN_NEEDED:
            return f"There is no folder at {item}."
    return ""


def found(name: str) -> str:
    """What LiteTUI uses by itself when the field is empty, if it is there."""
    from litetui import llm_backend

    if name == "llama_executable" and llm_backend.LLAMA_EXE.is_file():
        return str(llm_backend.LLAMA_EXE)
    if name == "claude_executable":
        return shutil.which("claude") or ""
    folder = {"strata_root": "strata", "xolotl_root": "xolotl", "basalt_root": "basalt"}.get(name)
    if folder and (llm_backend.LITESUITE_LLM / folder).is_dir():
        return str(llm_backend.LITESUITE_LLM / folder)
    return ""


def open_folder(name: str, value: str) -> None:
    folder = start_folder(name, value)
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 — a folder, shown in Explorer
    else:
        ttyguard.popen(["open" if sys.platform == "darwin" else "xdg-open", folder])
