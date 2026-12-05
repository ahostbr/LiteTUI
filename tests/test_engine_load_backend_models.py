"""Ryan's audit-page answers, 2026-12-04 (session rev 6):

- load_unload = "map": on an engine (Basalt, Strata, Xolotl, NInfer) /load picks (or names) the model, asks its
  context and starts the engine on it, or restarts it onto it; /unload is /engine stop.
- one_model_picker = "keep", note: "keep both as option but after doing /backend and selecting the backend it
  should show the models and let me set the model automatically still allowing /model on its own to override".
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from litetui.plugins import model_switch as ms
from litetui.settings import Settings


class _Engine:
    """basalt_engine's surface as /model reads it."""

    def __init__(self, packs):
        self.packs = packs

    def list_configs(self, settings):
        return self.packs

    def read_config(self, path):
        return {"pack": str(path)}

    def config_context(self, cfg):
        return None

    def install_root(self, settings):
        return Path("C:/basalt")


class _App:
    def __init__(self, tmp_path, backend="basalt", rpc=False):
        packs = [tmp_path / "Qwen3.8-FN-GSQ-IQ3_S.basalt", tmp_path / "Qwen4-35B-A3B-NVFP4.basalt"]
        self.backend = SimpleNamespace(name=backend, label=backend.title(), _engine=_Engine(packs),
                                       _setting_prefix=backend, _install_where="x")
        self.settings = Settings()
        self.convo_dir = None
        self._rpc = rpc
        self.said: list[str] = []
        self.workers = []

    def system_message(self, text):
        self.said.append(text)

    def update_header(self):
        pass

    def run_worker(self, coro, **kw):
        self.workers.append(coro)
        asyncio.run(coro)


@pytest.fixture
def seen(monkeypatch):
    calls = {"pick": [], "restart": [], "engine": [], "model": []}
    monkeypatch.setattr(ms, "pick", lambda app, title, rows, cb, **kw: calls["pick"].append((title, rows, cb)))
    monkeypatch.setattr(ms.context_choice, "ask", lambda app, backend, model, go: go(65536))
    monkeypatch.setattr(ms.context_choice, "settings_after", lambda s, backend, model, tokens: s)
    monkeypatch.setattr(ms, "_restart", lambda app, backend: calls["restart"].append(backend.name))
    monkeypatch.setattr(ms, "_cmd_engine", lambda app, name, arg: calls["engine"].append(arg))
    return calls


# ── /load on an engine ──────────────────────────────────────────────────────

def test_load_on_an_engine_opens_its_models_then_starts_on_the_pick(tmp_path, seen):
    app = _App(tmp_path)
    ms._cmd_load(app, "/load", "")
    (title, rows, picked), = seen["pick"]
    assert title == "Select a Basalt model (loaded when picked)"
    assert [label for _v, label in rows] == ["Qwen3.8-FN-GSQ-IQ3_S", "Qwen4-35B-A3B-NVFP4"]
    picked(rows[0][0])
    assert app.settings.basalt_config == rows[0][0]
    assert seen["restart"] == ["basalt"], "the start (or restart onto it) runs after the pick is saved"
    assert app.said[-1] == "Basalt model set to Qwen3.8-FN-GSQ-IQ3_S at 65,536 tokens of context — loading it now."


def test_load_with_a_model_name_skips_the_picker(tmp_path, seen):
    app = _App(tmp_path)
    ms._cmd_load(app, "/load", "qwen4-35b-a3b-nvfp4")
    assert seen["pick"] == []
    assert Path(app.settings.basalt_config).stem == "Qwen4-35B-A3B-NVFP4"
    assert seen["restart"] == ["basalt"]


def test_load_with_an_unknown_name_says_so_and_shows_the_picker(tmp_path, seen):
    app = _App(tmp_path)
    ms._cmd_load(app, "/load", "qwen9")
    assert app.said == ["No Basalt model named 'qwen9' — pick one:"]
    assert len(seen["pick"]) == 1 and seen["restart"] == []


def test_load_from_a_headless_child_never_starts_an_engine(tmp_path, seen):
    app = _App(tmp_path, rpc=True)
    ms._cmd_load(app, "/load", "")
    assert seen["pick"] == [] and seen["restart"] == []
    assert "/engine start serves it" in app.said[-1]


def test_model_alone_still_only_chooses(tmp_path, seen):
    app = _App(tmp_path)
    ms._pick_server_config(app)
    title, rows, picked = seen["pick"][0]
    assert title == "Select a Basalt model (served on the next /engine start)"
    picked(rows[1][0])
    assert seen["restart"] == []
    assert app.said[-1].endswith("— /engine start to serve it.")


# ── /unload on an engine ────────────────────────────────────────────────────

def test_unload_on_an_engine_is_engine_stop(tmp_path, seen):
    app = _App(tmp_path, backend="strata")
    ms._cmd_unload(app, "/unload", "")
    assert seen["engine"] == ["stop"]


# ── /backend, then its models ───────────────────────────────────────────────

class _SwitchApp:
    def __init__(self, current="lmstudio", rpc=False):
        self.backend = SimpleNamespace(name=current)
        self._rpc = rpc
        self.said = []
        self.connected = []

    def system_message(self, text):
        self.said.append(text)

    def apply_backend_change(self, choice):
        self.backend = SimpleNamespace(name=choice)

        class _Worker:
            async def wait(inner):
                self.connected.append(choice)
        return _Worker()

    def run_worker(self, coro, **kw):
        self.pending.append(coro)


def _in_loop(app, typed):
    """/backend as the app runs it: on the UI loop, then the queued worker."""
    async def go():
        app.pending = []
        ms._cmd_backend(app, "/backend", typed)
        for coro in app.pending:
            await coro
    asyncio.run(go())


def test_backend_then_shows_that_backends_models_after_the_reconnect(monkeypatch):
    order = []
    app = _SwitchApp()
    app.apply_backend_change = (lambda orig: lambda choice: (order.append("switch"), orig(choice))[1])(app.apply_backend_change)
    monkeypatch.setattr(ms, "_cmd_model", lambda a, name, arg: order.append(("model", a.backend.name, a.connected[:])))
    _in_loop(app, "basalt")
    assert order == ["switch", ("model", "basalt", ["basalt"])], "the model list opens once the reconnect is done"


def test_backend_already_current_still_shows_its_models(monkeypatch):
    shown = []
    app = _SwitchApp(current="basalt")
    monkeypatch.setattr(ms, "_cmd_model", lambda a, name, arg: shown.append(a.backend.name))
    _in_loop(app, "basalt")
    assert app.said == ["Already on basalt"] and shown == ["basalt"]


def test_backend_from_a_headless_child_opens_no_picker(monkeypatch):
    shown = []
    app = _SwitchApp(rpc=True)
    monkeypatch.setattr(ms, "_cmd_model", lambda a, name, arg: shown.append(1))
    _in_loop(app, "basalt")
    assert shown == [] and app.backend.name == "basalt"
