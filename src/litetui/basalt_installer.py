"""Installing and updating Basalt from inside LiteTUI.

A release is downloaded, checked (minisign signature on `release.json`, then the archive's SHA-256
from it), unpacked and given its `.venv` in a staging folder, and only a complete install is moved
to `litesuite_llm_dir()/basalt-v<version>`. No existing install is overwritten or removed; the only
thing deleted is this run's own staging folder. Nobody needs Python or CUDA installed first: uv
(shipped with LiteTUI) makes the `.venv`, fetching a Python when there is none, and cuBLAS comes
from NVIDIA's redistributable download.

WHERE IT COMES FROM is the two tables below and nowhere else.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import basalt_installs, minisign, ttyguard


@dataclass(frozen=True)
class Source:
    """A place Basalt releases come from, in Basalt's release-manifest format
    (docs/release-manifest.md). Another one, such as a build of our own for a model the official
    release does not know yet, is another row: they are asked in order."""
    name: str
    manifest: str          # URL of release.json; its signature is beside it at + ".minisig"
    download: str          # URL of an asset, with {tag} and {name}
    public_key: str


SOURCES = (
    Source("official",
           "https://github.com/jesdga95/basalt/releases/latest/download/release.json",
           "https://github.com/jesdga95/basalt/releases/download/{tag}/{name}",
           "RWRhA2IaIZdjqpYwsI09d0kn79OedZqql6BE0BIpxuM49IRvLdET+a65"),
)

#: The one library the release does not carry: NVIDIA's cuBLAS 13, from NVIDIA's redistributable
#: downloads (the one CUDA 13.0.2 lists, redistrib_13.0.2.json).
CUBLAS = {
    "windows-x64": {
        "url": "https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/"
               "libcublas-windows-x86_64-13.1.0.3-archive.zip",
        "sha256": "4ac4847bbe4f7709b244956fcfc32197a2954ee70b155cb67eebd9ee26f7e339",
        "size": 403672823,
    },
}
CUBLAS_DLLS = ("cublas64_13.dll", "cublasLt64_13.dll")
#: Within the server's own range (Basalt's pyproject: >=3.12, <3.15).
PYTHON = "3.13"
#: About what `uv sync` and, without a Python, the interpreter add to the download.
PACKAGES_SIZE = 60_000_000


class InstallError(Exception):
    """Said to the person as it is."""


def platform_key() -> str | None:
    machine = platform.machine().lower()
    arch = "x64" if machine in ("amd64", "x86_64") else "arm64" if machine in ("arm64", "aarch64") else None
    system = "windows" if sys.platform == "win32" else "linux" if sys.platform.startswith("linux") else None
    return f"{system}-{arch}" if system and arch else None


@dataclass
class Plan:
    """What one yes would download."""
    need: str
    version: str = ""
    tag: str = ""
    source: Source | None = None
    asset: dict | None = None
    cublas: dict | None = None
    min_driver: int | None = None
    root: Path | None = None        # "runtime": the install that only lacks the library

    @property
    def size(self) -> int:
        return ((self.asset["size"] + PACKAGES_SIZE) if self.asset else 0) + (self.cublas["size"] if self.cublas else 0)

    def describe(self) -> str:
        parts = []
        if self.asset:
            parts.append(f"Basalt {self.tag} from its GitHub releases ({_mb(self.asset['size'])})")
            parts.append(f"its Python packages (about {_mb(PACKAGES_SIZE)})")
        if self.cublas:
            parts.append(f"NVIDIA's cuBLAS library ({_mb(self.cublas['size'])})")
        driver = f" or newer, driver {self.min_driver}+" if self.min_driver else ""
        unsure = (" Whether this release runs your model can only be told once it is here."
                  if self.need == "unsupported" else "")
        return (f"To download: {', '.join(parts)} — about {_mb(self.size)} in all, into {basalt_installs.llm_dir()}. "
                f"Nothing you already have is changed. Basalt needs an NVIDIA RTX 50 card{driver}.{unsure}")


def _mb(size: int) -> str:
    return f"{size / 1e6:,.0f} MB"


def _open(url: str, timeout: float = 60.0):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "LiteTUI"}), timeout=timeout)


def manifest(source: Source) -> dict:
    """The source's signed release.json, or InstallError."""
    try:
        with _open(source.manifest) as r:
            data = r.read(1 << 20)
        with _open(source.manifest + ".minisig") as r:
            signature = r.read(1 << 16).decode("utf-8", "replace")
    except OSError as exc:
        raise InstallError(f"Could not reach the Basalt releases ({type(exc).__name__}). "
                           "Try /engine install again when this PC is online.") from exc
    if not minisign.verify(data, signature, source.public_key):
        raise InstallError("The Basalt release list failed its signature check, so nothing was downloaded.")
    try:
        body = json.loads(data)
        if body["schema"] != 1:
            raise InstallError("The Basalt release list has a newer format — update LiteTUI first.")
        _numbers(body["version"])
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallError("The Basalt release list could not be read.") from exc
    return body


def _numbers(version: str) -> tuple[int, int, int]:
    major, minor, patch = (int(part) for part in str(version).split("."))
    return major, minor, patch


def _runtime_needed(root: Path | None) -> dict | None:
    """The cuBLAS download, or None when this platform needs none or a copy is already here."""
    entry = CUBLAS.get(platform_key() or "")
    if entry is None or _library_folder(root) is not None:
        return None
    return entry


def _library_folder(root: Path | None) -> Path | None:
    """A folder already holding cuBLAS: beside the engine, on PATH, or in another install."""
    places = [root / "bin"] if root else []
    places += [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip()]
    places += [other / "bin" for other in basalt_installs.folders()]
    return next((p for p in places if all((p / name).is_file() for name in CUBLAS_DLLS)), None)


def plan(need: str, root: Path | None = None, sources=None) -> Plan:
    """What to download for `need` ("missing", "unsupported", "update" or "runtime"), or
    InstallError saying why there is nothing to do."""
    if need == "runtime" and root is not None:
        entry = CUBLAS.get(platform_key() or "")
        if entry is None:
            raise InstallError("LiteTUI has no cuBLAS download for this kind of computer.")
        return Plan(need, cublas=entry, root=root)
    key = platform_key()
    have = [basalt_installs.version(r) for r in basalt_installs.installs()]
    newest = ""
    for source in (SOURCES if sources is None else sources):
        body = manifest(source)
        asset = next((a for a in body.get("assets", ()) if a.get("platform") == key), None)
        if asset is None:
            raise InstallError("There is no Basalt release for this kind of computer.")
        newest = body["version"]
        # A clean install at least this new already is what the release would give.
        if any(v[:3] >= _numbers(newest) and v[3] for v in have):
            continue
        return Plan(need, version=newest, tag=body["tag"], source=source, asset=asset,
                    cublas=_runtime_needed(None), min_driver=body.get("min_driver"))
    tail = (" It cannot run this model yet; LiteTUI will offer a newer release when there is one."
            if need == "unsupported" else "")
    raise InstallError(f"The newest released Basalt (v{newest}) is already installed.{tail}")


def _download(url: str, target: Path, size: int, sha256: str, what: str, say) -> None:
    digest, done, shown = hashlib.sha256(), 0, 0
    try:
        with _open(url) as r, open(target, "wb") as fh:
            while chunk := r.read(1 << 20):
                done += len(chunk)
                if done > size:
                    break
                fh.write(chunk)
                digest.update(chunk)
                step = done * 10 // size
                if step > shown:
                    shown = step
                    say(f"Downloading {what}: {step * 10}% of {_mb(size)}")
    except OSError as exc:
        raise InstallError(f"Downloading {what} failed ({type(exc).__name__}: {exc}). Nothing was installed.") from exc
    if done != size or digest.hexdigest() != sha256.lower():
        raise InstallError(f"The download of {what} does not match its checksum, so it was not installed. Try again.")


def _unpack(archive: Path, name: str, into: Path) -> Path:
    """The release's one top folder, unpacked."""
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(into)
    else:
        with tarfile.open(archive) as t:
            t.extractall(into, filter="data")
    trees = [p for p in into.iterdir() if (p / "serve" / "server.py").is_file()]
    if len(trees) != 1:
        raise InstallError("The downloaded Basalt archive does not hold a Basalt release.")
    return trees[0]


def find_uv() -> str:
    try:
        from uv import find_uv_bin
        return find_uv_bin()
    except (ImportError, FileNotFoundError):
        found = shutil.which("uv")
    if not found:
        raise InstallError("LiteTUI's uv component is missing — reinstall LiteTUI, then /engine install.")
    return found


def make_venv(tree: Path) -> None:
    """`tree/.venv` with the versions the release's uv.lock pins. Relocatable: the folder moves."""
    uv = find_uv()
    env = {k: v for k, v in os.environ.items()
           if k not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON", "PYTHONHOME", "PYTHONPATH")}
    for args in (["venv", "--relocatable", "--python", PYTHON, str(tree / ".venv")],
                 ["sync", "--frozen", "--no-dev", "--python", PYTHON, "--project", str(tree)]):
        done = ttyguard.run([uv, *args], timeout=900, env=env, cwd=str(tree))
        if done.returncode:
            said = " ".join(str(done.stderr or done.stdout or "").split())[-600:]
            raise InstallError(f"Setting up Basalt's Python packages failed, so nothing was installed: {said}")


def _fetch_cublas(entry: dict, staging: Path, into: Path, say) -> None:
    archive = staging / "cublas.zip"
    _download(entry["url"], archive, entry["size"], entry["sha256"], "NVIDIA cuBLAS", say)
    say("Unpacking cuBLAS…")
    with zipfile.ZipFile(archive) as z:
        members = {m.rsplit("/", 1)[-1]: m for m in z.namelist() if m.rsplit("/", 1)[-1] in CUBLAS_DLLS}
        if len(members) != len(CUBLAS_DLLS):
            raise InstallError("NVIDIA's cuBLAS archive does not hold the expected files.")
        for name, member in members.items():
            with z.open(member) as src, open(staging / name, "wb") as dst:
                shutil.copyfileobj(src, dst)
    for name in CUBLAS_DLLS:
        os.replace(staging / name, into / name)


def _share_cublas(into: Path, root: Path) -> None:
    """A copy another install already has is linked in, so it is not downloaded twice. One on
    PATH needs nothing."""
    have = _library_folder(root)
    if have is None or have == into or str(have) in os.environ.get("PATH", "").split(os.pathsep):
        return
    for name in CUBLAS_DLLS:
        if not (into / name).exists():
            try:
                os.link(have / name, into / name)
            except OSError:
                shutil.copy2(have / name, into / name)


def _free_folder(version: str) -> Path:
    target = basalt_installs.llm_dir() / f"basalt-v{version}"
    n = 2
    while target.exists():
        target = target.with_name(f"basalt-v{version}-{n}")
        n += 1
    return target


def install(todo: Plan, say) -> Path:
    """Carry out `todo`; returns the install's folder. `say(line)` gets the progress."""
    llm = basalt_installs.llm_dir()
    llm.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".basalt-staging-", dir=llm))
    try:
        if todo.asset is None:
            _fetch_cublas(todo.cublas, staging, todo.root / "bin", say)
            return todo.root
        name = todo.asset["name"]
        archive = staging / "release"
        _download(todo.source.download.format(tag=todo.tag, name=name), archive, todo.asset["size"],
                  todo.asset["sha256"], f"Basalt {todo.tag}", say)
        say("Unpacking Basalt…")
        tree = _unpack(archive, name, staging / "tree")
        say("Setting up Basalt's Python packages…")
        make_venv(tree)
        if todo.cublas:
            _fetch_cublas(todo.cublas, staging, tree / "bin", say)
        else:
            _share_cublas(tree / "bin", tree)
        if not basalt_installs.usable(tree):
            raise InstallError(f"Basalt {todo.tag} came out incomplete (engine, server or .venv), "
                               "so it was not installed.")
        target = _free_folder(todo.version)
        os.rename(tree, target)
        return target
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        raise InstallError(f"Installing Basalt failed ({type(exc).__name__}: {exc}). Nothing was installed.") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)    # this run's own folder only
