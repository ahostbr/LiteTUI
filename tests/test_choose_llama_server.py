"""Picking llama.cpp with no llama-server known asks for the program instead of naming a setting."""
import asyncio
from types import SimpleNamespace

import pytest

from litetui import engine_detect, path_field
from litetui.plugins import model_switch
from litetui.settings import Settings


def _app():
    said = []
    return SimpleNamespace(settings=Settings(), convo_dir=None, system_message=said.append, _rpc=False,
                           is_headless=False), said


def _run(monkeypatch, app, running=None, chosen=None):
    switched = []
    monkeypatch.setattr(model_switch, "_switch_backend", lambda a, choice, **kw: switched.append((choice, kw["llama_checked"])))
    monkeypatch.setattr(engine_detect, "llama_cpp", lambda s: running)
    monkeypatch.setattr(path_field, "choose", lambda *a: chosen)
    asyncio.run(model_switch._choose_llama_server(app, make_default=False, then_pick=True))
    return switched


def test_the_chosen_program_is_kept_and_the_engine_switched(monkeypatch, tmp_path):
    program = tmp_path / "llama-server.exe"
    program.write_bytes(b"x")
    app, said = _app()
    assert _run(monkeypatch, app, chosen=str(program)) == [("llamacpp", True)]
    assert app.settings.llama_executable == str(program)
    assert "Choose llama-server" in said[0]


@pytest.mark.parametrize("name", [None, "something-else.exe"])
def test_nothing_or_a_wrong_file_changes_nothing(monkeypatch, tmp_path, name):
    chosen = None
    if name:
        (tmp_path / name).write_bytes(b"x")
        chosen = str(tmp_path / name)
    app, said = _app()
    assert _run(monkeypatch, app, chosen=chosen) == []
    assert app.settings.llama_executable == Settings().llama_executable


def test_a_running_server_needs_no_program(monkeypatch):
    app, said = _app()
    assert _run(monkeypatch, app, running=engine_detect.Found("llamacpp", "llama.cpp")) == [("llamacpp", True)]
    assert said == []


def test_headless_and_hosted_sessions_are_not_asked(monkeypatch):
    app, _ = _app()
    monkeypatch.setattr(model_switch.llm_backend, "llama_available", lambda s: False)
    assert model_switch._asks_for_llama_server(app) is True
    app.is_headless = True
    assert model_switch._asks_for_llama_server(app) is False
    app.is_headless, app._rpc = False, True
    assert model_switch._asks_for_llama_server(app) is False
