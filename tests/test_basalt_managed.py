"""Basalt found, picked, installed and updated by LiteTUI itself. Fake installs and a fake release
served on loopback: no engine or wheel is downloaded, nothing is run or loaded."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import struct
import threading
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from litetui import basalt_engine as eng
from litetui import basalt_installer, basalt_installs, basalt_offer, minisign
from litetui import settings as settings_mod
from litetui.llm_backend import BackendError
from litetui.settings import Settings


@pytest.fixture(autouse=True)
def _this_machine_is_left_out(monkeypatch, tmp_path):
    monkeypatch.setenv("LITESUITE_LLM_DIR", str(tmp_path / "llm"))
    monkeypatch.delenv("LITETUI_BASALT_ROOT", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.setattr(basalt_installs, "_ask_version", _said_version)
    monkeypatch.setattr(eng, "log_path", lambda: tmp_path / "logs" / "basalt.log")


def _said_version(exe: Path) -> str:
    return exe.read_bytes().split(b"\n")[0].decode()


ARCHES = ("qwen4exp", "hy4flash")


def _models_py(arches) -> str:
    return "def dialect_for(arch, template=None):\n" + "".join(
        f"    if arch == {a!r}:\n        return None\n" for a in arches)


def _install(tmp_path, name, version="0.11.0", *, arches=ARCHES, exe=b"", dlls=True, packs=()) -> Path:
    root = tmp_path / "llm" / name
    files = {".venv/Scripts/python.exe": b"", "bin/basalt.exe": f"v{version}\n".encode() + exe,
             "serve/server.py": b"", "serve/models/__init__.py": _models_py(arches).encode()}
    if dlls:
        files.update({f"bin/{n}": b"dll" for n in eng.CUBLAS_DLLS})
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    for pack in packs:
        _pack(root / "packs" / f"{pack}.basalt")
    return root


def _pack(path: Path, arch="qwen4exp", *, fmt=2, **meta) -> Path:
    body = json.dumps({"arch": arch, **meta}).encode()
    head = struct.pack("<8sIIQ40s", b"BASALTMF", fmt, 1, 0, b"")
    offset = len(head) + 128
    head += struct.pack("<64sQQ32s16s", b"meta", offset, len(body), b"", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + body)
    return path


# ── which install ───────────────────────────────────────────────────────────

def test_the_newest_install_is_used_with_no_path_set(tmp_path):
    _install(tmp_path, "basalt-old", "0.10.0", packs=["m"])
    new = _install(tmp_path, "basalt-new", "0.11.0")
    _install(tmp_path, "basalt-patched", "0.11.0 (abc-dirty)")
    assert eng.basalt_root(Settings()) == new
    assert basalt_installs.installs()[1].name == "basalt-patched"      # a clean build first


def test_an_install_that_is_not_usable_is_never_picked(tmp_path):
    good = _install(tmp_path, "basalt-good", "0.10.0")
    broken = _install(tmp_path, "basalt-broken", "0.12.0")
    (broken / "serve" / "server.py").unlink()
    old = _install(tmp_path, "basalt-oldvenv", "0.12.0")
    (old / "serve" / "server.py").write_text("import sys\nif sys.version_info < (3, 12):\n    pass\n")
    (old / ".venv" / "pyvenv.cfg").write_text("version = 3.11.0\n")
    assert basalt_installs.installs() == [good]


def test_an_older_install_is_used_only_for_what_the_newest_cannot_run(tmp_path):
    new = _install(tmp_path, "basalt-new", "0.11.0", arches=("qwen4exp",))
    old = _install(tmp_path, "basalt-old", "0.10.0", arches=("qwen4exp", "hy4flash"))
    qwen = _pack(tmp_path / "llm" / "basalt-models" / "q.basalt", "qwen4exp")
    hy = _pack(tmp_path / "llm" / "basalt-models" / "h.basalt", "hy4flash")
    assert eng.basalt_root(Settings(basalt_config=str(qwen))) == new
    assert eng.basalt_root(Settings(basalt_config=str(hy))) == old
    assert eng.basalt_root(Settings(basalt_config=str(hy))) == old          # the same pick again


@pytest.mark.parametrize("arches,exe,meta,why", [
    ((), b"", {}, "does not list"),                                         # an install that cannot say
    (("hy4flash",), b"@qwen4exp@models@basalt@@", {}, "without the hy4flash model code"),
    (("hy4flash",), b"mtp_fusion", {"dfly2": {"mtp_fusion": 1, "sample_from_anchor": 1, "tensors": {}}},
     "sample_from_anchor"),
    (("hy4flash",), b"", {"fmt": 9}, "pack format 9"),
    (("hy4flash",), b"@hy4flash@models@basalt@@ mtp_fusion", {"dfly2": {"mtp_fusion": 1, "tensors": {}}}, None),
])
def test_support_is_read_from_the_install(tmp_path, arches, exe, meta, why):
    root = _install(tmp_path, "basalt-x", arches=arches, exe=exe)
    (root / "docs").mkdir()
    (root / "docs" / "basalt-file-changelog.md").write_text("## Version 3\n## Version 2\n")
    meta = dict(meta)
    pack = _pack(tmp_path / "p.basalt", "hy4flash", fmt=meta.pop("fmt", 2), **meta)
    said = basalt_installs.unsupported(root, pack)
    assert said is None if why is None else why in said


def test_a_saved_root_inside_the_managed_folder_is_automatic_and_outside_it_wins(tmp_path, monkeypatch):
    old = _install(tmp_path, "basalt-old", "0.10.0")
    new = _install(tmp_path, "basalt-new", "0.11.0")
    assert eng.basalt_root(Settings(basalt_root=str(old))) == new
    mine = tmp_path / "my-build"
    assert eng.basalt_root(Settings(basalt_root=str(mine))) == mine
    monkeypatch.setenv("LITETUI_BASALT_ROOT", str(old))
    assert eng.basalt_root(Settings()) == old                               # the environment still wins


def test_loading_settings_empties_a_managed_root_and_keeps_an_own_one(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    path = settings_mod.settings_path(data)
    path.write_text(json.dumps({"basalt_root": str(tmp_path / "llm" / "basalt-0100")}), encoding="utf-8")
    assert settings_mod.load(data).basalt_root == ""
    path.write_text(json.dumps({"basalt_root": str(tmp_path / "mine")}), encoding="utf-8")
    assert settings_mod.load(data).basalt_root == str(tmp_path / "mine")


# ── the models ──────────────────────────────────────────────────────────────

def test_every_model_is_listed_once_wherever_it_is(tmp_path):
    old = _install(tmp_path, "basalt-old", "0.10.0", packs=["a", "b"])
    new = _install(tmp_path, "basalt-new", "0.11.0")
    (new / "packs").mkdir()
    (new / "packs" / "a.basalt").hardlink_to(old / "packs" / "a.basalt")
    shared = _pack(tmp_path / "llm" / "basalt-models" / "c.basalt")
    extra = _pack(tmp_path / "drive" / "d.basalt")
    listed = eng.list_packs(Settings(basalt_packs_dir=str(extra.parent)))
    assert sorted(p.name for p in listed) == ["a.basalt", "b.basalt", "c.basalt", "d.basalt"]
    assert new / "packs" / "a.basalt" in listed and shared in listed
    (old / "packs" / "a.basalt.launch.json").write_text('{"version": 1}')
    assert old / "packs" / "a.basalt" in eng.list_packs(Settings())        # the copy with its own settings


def test_a_saved_model_whose_engine_folder_is_gone_is_found_by_name(tmp_path):
    new = _install(tmp_path, "basalt-new", packs=["m", "n"])
    gone = tmp_path / "llm" / "basalt-0090" / "packs" / "m.basalt"
    assert eng.basalt_pack(Settings(basalt_config=str(gone))) == new / "packs" / "m.basalt"
    other = gone.with_name("never.basalt")
    assert eng.basalt_pack(Settings(basalt_config=str(other))) == other


# ── what a start says ───────────────────────────────────────────────────────

def test_a_start_says_what_is_missing_without_asking_anyone_to_type_a_path(tmp_path):
    pack = _pack(tmp_path / "llm" / "basalt-models" / "h.basalt", "hy4flash")
    settings = Settings(basalt_config=str(pack))
    with pytest.raises(basalt_installs.EngineNeeded, match="not installed yet") as none:
        eng.launch_plan(settings)
    root = _install(tmp_path, "basalt-a", arches=("qwen4exp",), dlls=False)
    with pytest.raises(basalt_installs.EngineNeeded, match="cannot run h") as cannot:
        eng.launch_plan(settings)
    (root / "serve" / "models" / "__init__.py").write_text(_models_py(ARCHES))
    basalt_installs._ARCHES.clear()
    basalt_installs._SUPPORT.clear()
    with pytest.raises(basalt_installs.EngineNeeded, match="cuBLAS") as library:
        eng.launch_plan(settings)
    assert [e.value.need for e in (none, cannot, library)] == ["missing", "unsupported", "runtime"]
    for said in (none, cannot, library):
        assert not any(word in str(said.value) for word in ("unpack", "basalt_root", "build it"))


# ── the signature ───────────────────────────────────────────────────────────

#: Basalt v0.11.0's own release.json and release.json.minisig, byte for byte (public).
REAL_SIGNATURE = """untrusted comment: signature from minisign secret key
RURhA2IaIZdjqvSfVpRYZF15Mdxx6Z6SLMzL8t1QDcWnTHhCr7TY2GMgUaXHLbt9Jbr4SEl5FuHaDDHeIxafPCWGzQjdxOHgfAU=
trusted comment: basalt v0.11.0
tgbZKspdwoH7VrInNTE9vBtRoQv9AHzrgWTRz19/znHZRMdmugf3y6Z5dOk8rKp2v2w4/SiiUGDYgthxxGvmBA==
"""


def _real_manifest() -> bytes:
    platforms = (
        ("linux-arm64", "tar.gz", 108422552, "bb0a8b880d118b54238ae6a092bdcb74f05839545360c92849776731c3321bdb", "13.0.2"),
        ("linux-x64", "tar.gz", 111094181, "393250d0c20e77e64867fb1edc11b9703d5d31d4ea129343b500070515854fdc", "13.0.2"),
        ("windows-arm64", "zip", 104911489, "ea50cdd760b3433482ca5d22a0e5e05864d06523fc2e59cc18e4d6fd2f894dfc", "13.5.0"),
        ("windows-x64", "zip", 106434979, "9858b53058cb57808cb44b49049cc90360767dee3efe430eceeefa06fdb1db65", "13.0.2"))
    assets = ",\n".join(
        f'    {{\n      "name": "basalt-v0.11.0-{p}.{ext}",\n      "platform": "{p}",\n      "size": {size},\n'
        f'      "sha256": "{sha}",\n      "cuda_version": "{cuda}"\n    }}' for p, ext, size, sha, cuda in platforms)
    return ('{\n  "schema": 1,\n  "version": "0.11.0",\n  "tag": "v0.11.0",\n'
            '  "commit": "14a54d72362ff3c92d15acc19fd3054cf20bc3b6",\n  "min_driver": 580,\n'
            f'  "assets": [\n{assets}\n  ]\n}}\n').encode()


def test_the_pinned_key_accepts_basalts_real_release_and_refuses_a_changed_one():
    key = basalt_installer.SOURCES[0].public_key
    assert minisign.verify(_real_manifest(), REAL_SIGNATURE, key)
    assert not minisign.verify(_real_manifest().replace(b"0.11.0", b"0.11.1"), REAL_SIGNATURE, key)
    assert not minisign.verify(_real_manifest(), REAL_SIGNATURE.replace("basalt v0.11.0", "basalt v9"), key)
    assert not minisign.verify(_real_manifest(), "garbage", key)


# ── installing, from a fake release on loopback ─────────────────────────────

_SECRET, _KEY_ID = 1234567, b"testkey!"


def _compress(point) -> bytes:
    z = pow(point[2], -1, minisign._P)
    x, y = point[0] * z % minisign._P, point[1] * z % minisign._P
    return (y | (x & 1) << 255).to_bytes(32, "little")


def _sign_raw(message: bytes) -> bytes:
    public = _compress(minisign._mul(_SECRET, minisign._B))
    r = int.from_bytes(hashlib.sha512(b"nonce" + message).digest(), "little") % minisign._L
    big_r = _compress(minisign._mul(r, minisign._B))
    k = int.from_bytes(hashlib.sha512(big_r + public + message).digest(), "little") % minisign._L
    return big_r + ((r + k * _SECRET) % minisign._L).to_bytes(32, "little")


def _sign(data: bytes) -> str:
    sig = _sign_raw(hashlib.blake2b(data).digest())
    return ("untrusted comment: test\n" + base64.b64encode(b"ED" + _KEY_ID + sig).decode()
            + "\ntrusted comment: test\n" + base64.b64encode(_sign_raw(sig + b"test")).decode() + "\n")


PUBLIC = base64.b64encode(b"Ed" + _KEY_ID + _compress(minisign._mul(_SECRET, minisign._B))).decode()


@pytest.fixture
def release(tmp_path, monkeypatch):
    """A loopback folder holding a signed release 9.0.0 and a cuBLAS archive, and the tables
    pointed at it. The .venv step is stood in for: it would fetch wheels."""
    served = tmp_path / "served"
    served.mkdir()

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(served)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    packed = io.BytesIO()
    top = "basalt-v9.0.0-windows-x64"
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr(f"{top}/bin/basalt.exe", "v9.0.0\n")
        z.writestr(f"{top}/serve/server.py", "")
        z.writestr(f"{top}/serve/models/__init__.py", _models_py(ARCHES))
    (served / "engine.zip").write_bytes(packed.getvalue())
    library = io.BytesIO()
    with zipfile.ZipFile(library, "w") as z:
        for name in eng.CUBLAS_DLLS:
            z.writestr(f"libcublas-archive/bin/x64/{name}", "dll")
    (served / "cublas.zip").write_bytes(library.getvalue())

    def publish(sha=None):
        data = json.dumps({"schema": 1, "version": "9.0.0", "tag": "v9.0.0", "min_driver": 580, "assets": [
            {"name": "engine.zip", "platform": "windows-x64", "size": len(packed.getvalue()),
             "sha256": sha or hashlib.sha256(packed.getvalue()).hexdigest()}]}).encode()
        (served / "release.json").write_bytes(data)
        (served / "release.json.minisig").write_text(_sign(data))

    publish()
    source = basalt_installer.Source("fake", f"{base}/release.json", base + "/{name}", PUBLIC)
    monkeypatch.setattr(basalt_installer, "SOURCES", (source,))
    monkeypatch.setattr(basalt_installer, "platform_key", lambda: "windows-x64")
    monkeypatch.setattr(basalt_installer, "CUBLAS", {"windows-x64": {
        "url": f"{base}/cublas.zip", "size": len(library.getvalue()),
        "sha256": hashlib.sha256(library.getvalue()).hexdigest()}})

    def venv(tree: Path):
        (tree / ".venv" / "Scripts").mkdir(parents=True)
        (tree / ".venv" / "Scripts" / "python.exe").write_bytes(b"")

    monkeypatch.setattr(basalt_installer, "make_venv", venv)
    yield SimpleNamespace(publish=publish, served=served, source=source)
    server.shutdown()
    server.server_close()


def _left_in(tmp_path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "llm").iterdir())


def test_an_empty_pc_gets_a_complete_install_that_is_then_picked(tmp_path, release):
    todo = basalt_installer.plan("missing")
    assert todo.tag == "v9.0.0" and todo.cublas and "download" in todo.describe()
    said = []
    folder = basalt_installer.install(todo, said.append)
    assert folder == tmp_path / "llm" / "basalt-v9.0.0" and _left_in(tmp_path) == ["basalt-v9.0.0"]
    assert all((folder / "bin" / n).is_file() for n in eng.CUBLAS_DLLS)
    assert any("100%" in line for line in said)
    assert eng.basalt_root(Settings()) == folder
    with pytest.raises(basalt_installer.InstallError, match="already installed"):
        basalt_installer.plan("update")


def test_an_update_goes_beside_the_old_one_and_reuses_its_cublas(tmp_path, release):
    old = _install(tmp_path, "basalt-v0.10.0", "0.10.0")
    (tmp_path / "llm" / "basalt-v9.0.0").mkdir()                    # somebody's folder: never touched
    (tmp_path / "llm" / "basalt-v9.0.0" / "keep").write_text("mine")
    todo = basalt_installer.plan("update")
    assert todo.cublas is None
    folder = basalt_installer.install(todo, lambda line: None)
    assert folder.name == "basalt-v9.0.0-2" and (old / "bin" / "basalt.exe").is_file()
    assert (tmp_path / "llm" / "basalt-v9.0.0" / "keep").read_text() == "mine"
    assert (folder / "bin" / eng.CUBLAS_DLLS[0]).is_file()


@pytest.mark.parametrize("breaks", ["checksum", "venv", "signature"])
def test_a_download_that_fails_leaves_no_install(tmp_path, release, monkeypatch, breaks):
    if breaks == "checksum":
        release.publish(sha="0" * 64)
    if breaks == "venv":
        def fail(tree):
            raise basalt_installer.InstallError("no packages")
        monkeypatch.setattr(basalt_installer, "make_venv", fail)
    if breaks == "signature":
        with open(release.served / "release.json", "ab") as fh:
            fh.write(b" ")
    with pytest.raises(basalt_installer.InstallError):
        basalt_installer.install(basalt_installer.plan("missing"), lambda line: None)
    assert basalt_installs.folders() == []
    assert not (tmp_path / "llm").exists() or _left_in(tmp_path) == []


def test_a_second_source_is_asked_when_the_first_has_nothing_new(tmp_path, release):
    _install(tmp_path, "basalt-v9.0.0", "9.0.0")
    newer = release.served / "newer.json"
    body = json.loads((release.served / "release.json").read_bytes())
    data = json.dumps({**body, "version": "9.1.0", "tag": "v9.1.0"}).encode()
    newer.write_bytes(data)
    (release.served / "newer.json.minisig").write_text(_sign(data))
    ours = basalt_installer.Source("ours", release.source.manifest.replace("release.json", "newer.json"),
                                   release.source.download, PUBLIC)
    assert basalt_installer.plan("unsupported", sources=(release.source, ours)).source.name == "ours"


def test_only_the_missing_library_is_added_to_an_install(tmp_path, release):
    root = _install(tmp_path, "basalt-a", dlls=False)
    basalt_installer.install(basalt_installer.plan("runtime", root), lambda line: None)
    assert eng.runtime_missing(root) is None


# ── asking, and going on with what the person was doing ─────────────────────

class _App(SimpleNamespace):
    def __init__(self, **more):
        super().__init__(said=[], **more)

    def system_message(self, text):
        self.said.append(text)

    def call_from_thread(self, fn, *args):
        fn(*args)


@pytest.mark.parametrize("answer,installed", [("yes", True), ("no", False), (None, False)])
def test_nothing_is_downloaded_without_a_yes(tmp_path, release, monkeypatch, answer, installed):
    asked = []

    def pick(app, title, rows, callback):
        asked.append(title)
        callback(answer)

    monkeypatch.setattr(basalt_offer, "pick", pick)
    app = _App()
    assert asyncio.run(basalt_offer.offer(app, "missing")) is installed
    assert bool(basalt_installs.installs()) is installed
    assert "Install Basalt v9.0.0?" in asked[0] and "MB" in asked[0]


def test_a_headless_seat_is_told_and_nothing_is_fetched(monkeypatch):
    monkeypatch.setattr(basalt_installer, "plan", lambda *a, **k: pytest.fail("fetched"))
    app = _App(_rpc=True)
    assert asyncio.run(basalt_offer.offer(app, "missing")) is False
    assert "/engine install" in app.said[0]


def test_a_start_that_needs_the_engine_installs_it_and_then_starts(monkeypatch):
    from litetui.plugins import model_switch

    starts = []

    class Backend:
        label = "Basalt"
        start_notice = "Starting"

        async def start_engine(self, *, notice=None, progress=None):
            starts.append(1)
            if len(starts) == 1:
                raise basalt_installs.EngineNeeded("missing", "Basalt is not installed yet")
            return "started"

    async def offer(app, need, root=None):
        return True

    async def reconnected(worker):
        return None

    monkeypatch.setattr(basalt_offer, "offer", offer)
    monkeypatch.setattr(model_switch, "await_reconnect", reconnected)
    app = _App(connect=lambda: None)
    assert asyncio.run(model_switch._start_then_reconnect(app, Backend())) is True
    assert len(starts) == 2 and app.said[-1] == "started"


def test_an_ordinary_refusal_is_still_said_and_offers_nothing(monkeypatch):
    from litetui.plugins import model_switch

    class Backend:
        start_notice = "Starting"

        async def start_engine(self, **_):
            raise BackendError("the card is full")

    monkeypatch.setattr(basalt_offer, "offer", lambda *a: pytest.fail("offered"))
    app = _App()
    assert asyncio.run(model_switch._start_then_reconnect(app, Backend())) is False
    assert app.said == ["the card is full"]
