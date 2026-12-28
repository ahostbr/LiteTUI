"""An installed LiteTUI keeps a person's data in their own folder, and brings the old data over."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from litetui import data_home

SRC = Path(data_home.__file__).resolve().parents[1]


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def old(tmp_path):
    """What an installed 2.0.0 left in the environment's Lib folder."""
    lib = tmp_path / "env" / "Lib"
    for name, text in {
        "settings.json": '{"user_name": "Alex"}',
        "jobs.json": "[]",
        ".litetui-data.json": '{"version": 1, "writer_protocol": 1}',
        ".agents/Ada/soul.md": "Ada",
        ".agents/Ada/conversations/c1/convo.jsonl": "one\n",
        ".agents/Ada/.agent.lease": "held",
        ".agents/README.txt": "readme",
        ".convos/c0/convo.jsonl": "zero\n",
        "os.py": "# Python's own file",
        "site-packages/litetui/paths.py": "",
        "settings.json.lock": "",
        "logs/egress.jsonl": "log",
    }.items():
        path = lib / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return lib


def test_everything_a_person_would_miss_is_copied_and_the_old_copy_stays(old, tmp_path):
    home, before = tmp_path / "home", _tree(old)
    said = data_home.bring_over(old, home)
    assert str(home) in said and str(old) in said
    got = _tree(home)
    receipt = json.loads(got.pop(data_home.RECEIPT))
    assert set(got) == {"settings.json", "jobs.json", ".litetui-data.json", ".agents/Ada/soul.md", ".agents/README.txt",
                        ".agents/Ada/conversations/c1/convo.jsonl", ".convos/c0/convo.jsonl"}
    assert all(got[name] == before[name] for name in got)
    assert _tree(old) == before
    assert receipt[str(old)]["already_there"] == []


def test_once_only_and_a_deleted_conversation_does_not_come_back(old, tmp_path):
    home = tmp_path / "home"
    data_home.bring_over(old, home)
    shutil.rmtree(home / ".convos" / "c0")
    assert data_home.bring_over(old, home) is None
    assert not (home / ".convos" / "c0").exists()


def test_what_the_user_has_already_is_never_replaced(old, tmp_path):
    home = tmp_path / "home"
    (home / ".agents" / "Ada").mkdir(parents=True)
    (home / ".agents" / "Ada" / "soul.md").write_text("newer", encoding="utf-8")
    (home / "settings.json").write_text("{}", encoding="utf-8")
    data_home.bring_over(old, home)
    assert (home / ".agents" / "Ada" / "soul.md").read_text(encoding="utf-8") == "newer"
    assert (home / "settings.json").read_text(encoding="utf-8") == "{}"
    assert (home / ".convos" / "c0" / "convo.jsonl").is_file()
    there = json.loads((home / data_home.RECEIPT).read_text(encoding="utf-8"))[str(old)]["already_there"]
    assert there == ["settings.json", ".agents/Ada"]


def test_stopped_half_way_the_next_start_finishes(old, tmp_path, monkeypatch):
    home, real, calls = tmp_path / "home", data_home._copy, []

    def breaks(source, target):
        calls.append(source)
        if len(calls) == 3:
            raise OSError("disk full")
        real(source, target)

    monkeypatch.setattr(data_home, "_copy", breaks)
    with pytest.raises(OSError):
        data_home.bring_over(old, home)
    assert not (home / data_home.RECEIPT).exists()
    monkeypatch.setattr(data_home, "_copy", real)
    assert data_home.bring_over(old, home)
    assert (home / ".convos" / "c0" / "convo.jsonl").is_file()
    assert not list(home.rglob("*.part"))


def test_a_fresh_install_says_and_writes_nothing(tmp_path):
    (tmp_path / "Lib").mkdir()
    assert data_home.bring_over(tmp_path / "Lib", tmp_path / "home") is None
    assert not (tmp_path / "home").exists()


def test_a_large_copy_is_announced_before_it_starts(old, tmp_path, monkeypatch):
    said, real = [], data_home._copy
    monkeypatch.setattr(data_home, "_say", said.append)
    monkeypatch.setattr(data_home, "_copy", lambda s, t: (said.append("copy"), real(s, t)))
    monkeypatch.setattr(data_home, "LARGE", 10)
    data_home.bring_over(old, tmp_path / "home")
    assert "is copying" in said[0] and said[1] == "copy"
    said.clear()
    monkeypatch.setattr(data_home, "LARGE", 10**6)
    data_home.bring_over(old, tmp_path / "second")
    assert set(said) == {"copy"}


def test_the_window_says_what_the_copy_said(monkeypatch):
    """Printed before the window opens, a failed copy looked like lost conversations."""
    import asyncio

    from _owned_seat import owned_app

    def fails():
        raise OSError("disk full")

    monkeypatch.setattr(data_home, "said", None)
    monkeypatch.setattr(data_home, "bring_over", fails)
    monkeypatch.setattr(data_home, "_say", lambda text: None)
    data_home.bring_over_at_start()
    lines = []

    async def body():
        app = owned_app()
        app._connect = lambda: None
        app._system = lambda text, *a, **k: lines.append(str(text))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()

    asyncio.run(body())
    assert [line for line in lines if "could not copy all of your earlier data" in line and "disk full" in line]


def _asked(package_parent: Path, home: Path, **more) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("LITETUI_DATA_ROOT", "PYTHONPATH")}
    env |= {"USERPROFILE": str(home), "HOME": str(home), "PYTHONPATH": str(package_parent), **more}
    done = subprocess.run([sys.executable, "-c", "from litetui import paths; print(paths.data_root())"],
                          env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_a_checkout_keeps_its_data_and_an_installed_copy_uses_the_users_folder(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    assert _asked(SRC, home) == str(SRC.parent)
    site = tmp_path / "env" / "Lib" / "site-packages"
    shutil.copytree(SRC / "litetui", site / "litetui", ignore=shutil.ignore_patterns("__pycache__"))
    assert _asked(site, home) == str(home / ".litetui")
    assert _asked(site, home, LITETUI_DATA_ROOT=str(tmp_path / "mine")) == str(tmp_path / "mine")
