"""Which Basalt installs this PC has, which one runs a pack, and which packs the person has.

Nobody types a path: every `basalt*` folder under `litesuite_llm_dir()` that holds the engine,
the server and a new enough `.venv` is a candidate, newest version first, and the first that can
run the chosen pack is used. `basalt_root` (or LiteSuite's `basaltRoot`) is an expert's override
for a build kept somewhere else; one that points inside the managed folder means "automatic".

WHETHER AN ENGINE RUNS A PACK is read from the install, never guessed from its version:
  * `serve/models/__init__.py` `dialect_for` names the architectures the server accepts ("a file
    of an unknown architecture is refused"); an install without it cannot say, so it is not picked;
  * the executable's own model symbols name the architectures compiled into it (a build can carry
    only some: `BASALT_MODELS`);
  * a pack's drafter (`dfly2` / `dflash2` / `dmtp` in its `meta`) states its settings by name, and
    an engine that reads a setting carries its name: Hy4.1's drafter is `hy4flash` like Hy4's, and
    only an engine holding `sample_from_anchor` and the rest can run it;
  * `docs/basalt-file-changelog.md` names the newest pack format the engine reads.
"""
from __future__ import annotations

import ast
import json
import mmap
import os
import re
import struct
from pathlib import Path

from . import ninfer_engine, strata_engine, ttyguard
from .llm_backend import BackendError

ROOT_ENV = "LITETUI_BASALT_ROOT"
#: Models that belong to the person and to no engine folder.
MODELS_FOLDER = "basalt-models"
#: Folders of an install that hold packs.
PACK_DIRS = ("packs", "models")
#: Architecture names that run in another family's model code.
_FAMILY = {"qwen35moe": "qwen35", "hy_v4_flash": "hy4flash", "glm5-next": "glm5next"}
_DRAFTERS = ("dfly2", "dflash2", "dmtp")


class EngineNeeded(BackendError):
    """A start LiteTUI can fix by installing: `need` is "missing", "unsupported" or "runtime"."""

    def __init__(self, need: str, message: str, root: Path | None = None) -> None:
        super().__init__(message)
        self.need, self.root = need, root


def llm_dir() -> Path:
    return ninfer_engine.litesuite_llm_dir()


def models_dir() -> Path:
    return llm_dir() / MODELS_FOLDER


def managed(path) -> bool:
    """Is `path` inside the folder LiteTUI's engines are kept in?"""
    return Path(os.path.abspath(path)).is_relative_to(os.path.abspath(llm_dir()))


def override_root(settings) -> Path | None:
    """The expert's own build, or None for automatic."""
    env = os.environ.get(ROOT_ENV, "").strip()
    if env:
        return Path(env)
    chosen = str(getattr(settings, "basalt_root", "") or "").strip() or strata_engine.litesuite_folder("basaltRoot")
    return Path(chosen) if chosen and not managed(chosen) else None


# ── the installs ────────────────────────────────────────────────────────────

def folders() -> list[Path]:
    """Every `basalt*` folder beside the other engines, usable or not."""
    try:
        return sorted(p for p in llm_dir().glob("basalt*") if p.is_dir() and p.name != MODELS_FOLDER)
    except OSError:
        return []


def usable(root: Path) -> bool:
    from . import basalt_engine

    return (basalt_engine.engine_exe(root).is_file() and (root / "serve" / "server.py").is_file()
            and basalt_engine.server_python(root).is_file() and basalt_engine.python_too_old(root) is None)


_VERSIONS: dict = {}


def _ask_version(exe: Path) -> str:
    out = ttyguard.run([str(exe), "--version"], timeout=15)
    return str(getattr(out, "stdout", out) or "")


def version(root: Path) -> tuple[int, int, int, int]:
    """(major, minor, patch, clean build) from `basalt --version`, zeros when it does not say.
    Asked once per executable file."""
    from . import basalt_engine

    exe = basalt_engine.engine_exe(root)
    try:
        key = (str(exe), exe.stat().st_mtime_ns)
    except OSError:
        return (0, 0, 0, 0)
    if key not in _VERSIONS:
        try:
            said = _ask_version(exe)
        except Exception:  # noqa: BLE001 - an old build without --version, or one that cannot run
            said = ""
        found = re.search(r"\bv?(\d+)\.(\d+)\.(\d+)", said)
        _VERSIONS[key] = ((*map(int, found.groups()), int("-dirty" not in said)) if found else (0, 0, 0, 0))
    return _VERSIONS[key]


def version_text(root: Path) -> str:
    major, minor, patch, _clean = version(root)
    return f"v{major}.{minor}.{patch}"


_ARCHES: dict = {}


def served_arches(root: Path) -> frozenset[str]:
    """The architectures the install's server names in `dialect_for`; empty when it cannot say."""
    source = root / "serve" / "models" / "__init__.py"
    try:
        key = (str(source), source.stat().st_mtime_ns)
        if key not in _ARCHES:
            tree = ast.parse(source.read_text(encoding="utf-8"))
            _ARCHES[key] = frozenset(
                const.value
                for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef) and fn.name == "dialect_for"
                for test in ast.walk(fn) if isinstance(test, ast.Compare) and getattr(test.left, "id", None) == "arch"
                for const in ast.walk(test) if isinstance(const, ast.Constant) and isinstance(const.value, str))
        return _ARCHES[key]
    except (OSError, SyntaxError, ValueError):
        return frozenset()


def installs() -> list[Path]:
    """The usable installs, the preferred one first: newest version, a clean build before a patched
    one, then the one serving more architectures, then the folder name."""
    return sorted((r for r in folders() if usable(r)),
                  key=lambda r: (version(r), len(served_arches(r)), r.name), reverse=True)


# ── can it run this pack ────────────────────────────────────────────────────

def _pack_needs(pack) -> tuple[int, str | None, dict[str, list[str]]]:
    """(format version, architecture, drafter -> setting names) of a pack; (0, None, {}) unread."""
    from . import basalt_engine

    try:
        with open(pack, "rb") as fh:
            head = fh.read(basalt_engine._PACK_HEADER_BYTES)
            magic, fmt, count, _size, _pad = basalt_engine._PACK_HEADER.unpack_from(head, 0)
            if magic != basalt_engine._PACK_MAGIC:
                return 0, None, {}
            drafters = {}
            for i in range(count):
                raw, off, size, _digest, _x = basalt_engine._PACK_ENTRY.unpack_from(
                    head, basalt_engine._PACK_HEADER.size + i * basalt_engine._PACK_ENTRY.size)
                if raw.rstrip(b"\0") == b"meta" and 0 < size <= basalt_engine._META_LIMIT:
                    fh.seek(off)
                    meta = json.loads(fh.read(size))
                    drafters = {name: [k for k in meta[name] if k != "tensors"]
                                for name in _DRAFTERS if isinstance(meta.get(name), dict)}
                    break
        return fmt, basalt_engine.pack_arch(pack), drafters
    except (OSError, struct.error, ValueError, AttributeError, TypeError):
        return 0, None, {}


_SUPPORT: dict = {}


def unsupported(root: Path, pack) -> str | None:
    """Why the install cannot run this pack, or None. A file that names no architecture is left
    to the engine."""
    from . import basalt_engine

    exe = basalt_engine.engine_exe(root)
    try:
        stat = os.stat(pack)
        key = (str(root), exe.stat().st_mtime_ns, str(pack), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None
    if key not in _SUPPORT:
        _SUPPORT[key] = _why_not(root, exe, pack)
    return _SUPPORT[key]


def _why_not(root: Path, exe: Path, pack) -> str | None:
    fmt, arch, drafters = _pack_needs(pack)
    if arch is None:
        return None
    try:
        log = (root / "docs" / "basalt-file-changelog.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        log = ""
    reads = max((int(n) for n in re.findall(r"^## Version (\d+)", log, re.MULTILINE)), default=0)
    if reads and fmt > reads:
        return f"its pack format {fmt} is newer than this Basalt reads"
    if arch not in served_arches(root):
        return f"this Basalt does not list the architecture {arch}"
    try:
        with open(exe, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as binary:
            family = _FAMILY.get(arch, arch)
            says = binary.find(b"@models@basalt@@") >= 0 or binary.find(b"basalt6models") >= 0
            if says and (binary.find(f"@{family}@models@basalt@@".encode()) < 0
                         and binary.find(f"basalt6models{len(family)}{family}".encode()) < 0):
                return f"this build was made without the {arch} model code"
            unknown = [k for keys in drafters.values() for k in keys if binary.find(k.encode()) < 0]
    except (OSError, ValueError):      # an empty or unreadable executable says nothing
        unknown = [k for keys in drafters.values() for k in keys]
    if unknown:
        return f"its drafter needs settings this Basalt does not have ({', '.join(unknown[:3])})"
    return None


def pick(settings, pack) -> Path | None:
    """The install to run `pack` with: the override, else the preferred install that supports it,
    else the preferred one (the start then says why not). None when there is no usable install."""
    mine = override_root(settings)
    if mine is not None:
        return mine
    found = installs()
    if not found:
        return None
    if pack is None or not Path(pack).is_file():
        return found[0]
    return next((r for r in found if unsupported(r, pack) is None), found[0])


def need(settings) -> EngineNeeded | None:
    """What LiteTUI would have to install before the chosen model can start, or None."""
    from . import basalt_engine

    if override_root(settings) is not None:
        return None
    pack = basalt_engine.basalt_pack(settings)
    root = pick(settings, pack)
    if root is None:
        return EngineNeeded("missing", "Basalt, the engine that runs these models, is not installed yet — "
                                       "/engine install gets it.")
    why = unsupported(root, pack) if pack is not None else None
    if why:
        return EngineNeeded("unsupported", f"The Basalt installed here cannot run {Path(pack).stem}: {why}. "
                                           "/engine update looks for one that can.")
    if basalt_engine.runtime_missing(root):
        return EngineNeeded("runtime", "Basalt needs NVIDIA's cuBLAS library, which is not on this PC — "
                                       "/engine install gets it.", root)
    return None


# ── the person's models ─────────────────────────────────────────────────────

def _identity(path: Path) -> tuple[tuple[str, int], tuple[int, int] | None] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (path.name.lower(), st.st_size), (st.st_dev, st.st_ino) if st.st_ino else None


def packs(settings) -> list[Path]:
    """Every model once. The same file in several places (hard links, copies of one name and size)
    keeps one path: one with its `.launch.json` first, then the override build, `basalt-models`,
    `basalt_packs_dir`, then the installs, preferred first."""
    mine = override_root(settings)
    ranked = installs()
    others = ranked + [r for r in reversed(folders()) if r not in ranked]
    extra = str(getattr(settings, "basalt_packs_dir", "") or "").strip()
    places = [mine / name for name in PACK_DIRS] if mine is not None else []
    places += [models_dir()] + ([Path(extra)] if extra else [])
    places += [root / name for root in others for name in PACK_DIRS]
    found = []
    for folder in places:
        if folder.is_dir():
            found += [p for p in sorted(folder.glob("*.basalt")) if p.is_file()]
    found.sort(key=lambda p: not p.with_name(p.name + ".launch.json").is_file())   # stable: place order kept
    seen: set = set()
    kept = []
    for path in found:
        who = _identity(path)
        if who is None or who[0] in seen or (who[1] is not None and who[1] in seen):
            continue
        seen.update(k for k in who if k is not None)
        kept.append(path)
    return sorted(kept)


def same_model(chosen: Path, listed: list[Path]) -> Path | None:
    """The listed entry for a saved path: the same file, or the same name and size; for a path that
    is gone (its engine folder was removed), the same name."""
    if chosen in listed:
        return chosen
    want = _identity(chosen)
    for path in listed:
        if want is None:
            if path.name.lower() == chosen.name.lower():
                return path
        else:
            have = _identity(path)
            if have and (have[0] == want[0] or (want[1] is not None and have[1] == want[1])):
                return path
    return None
