"""The header names an engine backend's /model pick at once, with the engine's state beside it.

Ryan, 2026-12-04: *"the header doesnt agree untill the model fully loads after doing slash model and going threw
the confirm and set context dialog ... only after slash engine start and the model gets fully loaded will the
header change"*, then *"i want the header to change right away"*. Seen on his seat: the header and the registry
said Qwen4-35B-A3B-NVFP4 while Basalt served Qwen3.8-FN-GSQ-IQ3_S.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from litetui.app import LiteTUI
from litetui.plugins import model_switch

OLD, NEW = "Qwen4-35B-A3B-NVFP4", "Qwen3.8-FN-GSQ-IQ3_S"


def _app(model_id="", rows=(), pick=None, loading=False, backend="basalt", authority=None):
    app = SimpleNamespace(
        backend=SimpleNamespace(name=backend, label=backend.title()),
        model_id=model_id,
        model_rows={k: SimpleNamespace(key=k, loaded=loaded) for k, loaded in rows},
        _engine_pick=pick, _engine_loading=loading, _agent_session=None)
    if authority is not None:
        app._agent_session = SimpleNamespace(authority=SimpleNamespace(model=authority))
    return app


def label(app):
    return LiteTUI._header_model_label(app)


# ── the label, state by state ────────────────────────────────────────────────

def test_a_pick_shows_at_once_and_never_as_the_running_model():
    app = _app(OLD, [(OLD, True)], pick=("basalt", NEW))
    assert label(app) == f"{NEW} (not loaded; {OLD} serving)"


def test_a_pick_with_no_engine_up_says_not_started():
    assert label(_app("", [], pick=("basalt", NEW))) == f"{NEW} (not started)"


def test_during_the_start_it_says_loading():
    assert label(_app(OLD, [(OLD, True)], pick=("basalt", NEW), loading=True)) == f"{NEW} (loading)"


def test_once_the_engine_serves_it_it_says_ready():
    assert label(_app(NEW, [(NEW, True)])) == f"{NEW} (ready)"


def test_a_listed_model_without_weights_in_is_not_loaded_not_ready():
    assert label(_app(NEW, [(NEW, False)])) == f"{NEW} (not loaded)"


def test_an_owned_seat_with_no_pick_this_session_shows_its_chosen_model():
    assert label(_app("", [], authority=NEW)) == f"{NEW} (not started)"


def test_a_pick_made_on_another_engine_is_not_shown_on_this_one():
    assert label(_app(OLD, [(OLD, True)], pick=("strata", NEW))) == f"{OLD} (ready)"


def test_other_backends_keep_the_bare_model_id():
    assert label(_app("qwen/qwen3.8-27b", [("qwen/qwen3.8-27b", True)], backend="lmstudio")) == "qwen/qwen3.8-27b"


# ── the pick and the start set and clear that state ──────────────────────────

class _PickApp:
    def __init__(self):
        self.backend = SimpleNamespace(name="basalt")
        self.headers = 0
        self.remembered = []
        self._agent_session = object()
        self._user_model_choice = None
        self._cli_initial_model = "launch-model"

    def update_header(self):
        self.headers += 1

    def _remember_for_this_convo(self, field, value):
        self.remembered.append((field, value))

    def retire_cli_model(self, selected=None):
        self._cli_initial_model = None
        self._user_model_choice = selected


def test_the_pick_refreshes_the_header_and_publishes_the_chosen_model_without_touching_model_id():
    app = _PickApp()
    model_switch._record_engine_pick(app, NEW)
    assert app._engine_pick == ("basalt", NEW)
    assert app.headers == 1
    assert app.remembered == [("model", NEW)], "the owned seat's registry model follows the pick"
    assert app._user_model_choice == NEW, "the next connect selects it once the engine serves it"
    assert not hasattr(app, "model_id"), "model_id stays the SERVED model: autostart and sends read it"


def test_a_start_says_loading_then_clears_the_pick_once_connected():
    seen = []

    class _App(_PickApp):
        _pending_input = []

        def system_message(self, text):
            pass

        call_from_thread = lambda self, fn, *a: fn(*a)   # noqa: E731

        def connect(self):
            return None

    app = _App()
    app._engine_pick = ("basalt", NEW)

    async def start_engine(notice=None, progress=None):
        seen.append(app._engine_loading)
        return "started"

    app.backend.start_engine = start_engine
    assert asyncio.run(model_switch.start_and_connect(app, app.backend)) is True
    assert seen == [True], "the header reads 'loading' while the engine starts"
    assert app._engine_loading is False and app._engine_pick is None
    assert app.headers >= 2


def test_a_failed_start_keeps_the_pick_and_ends_loading():
    from litetui import llm_backend

    class _App(_PickApp):
        _pending_input = []
        said = []

        def system_message(self, text):
            self.said.append(text)

        call_from_thread = lambda self, fn, *a: fn(*a)   # noqa: E731

    app = _App()
    app._engine_pick = ("basalt", NEW)

    async def start_engine(notice=None, progress=None):
        raise llm_backend.BackendError("could not start")

    app.backend.start_engine = start_engine
    assert asyncio.run(model_switch.start_and_connect(app, app.backend)) is False
    assert app._engine_loading is False and app._engine_pick == ("basalt", NEW)


# ── a send between the pick and the load says what to do ─────────────────────

def test_the_refusal_names_the_chosen_model_the_served_one_and_the_command():
    app = SimpleNamespace(backend=SimpleNamespace(name="basalt"), model_id=OLD)
    words = LiteTUI._model_disagrees_words(app, NEW)
    assert words == f"{NEW} is chosen but not loaded: the engine still serves {OLD}. /engine restart loads {NEW}."


def test_other_backends_keep_the_authority_refusal_words():
    app = SimpleNamespace(backend=SimpleNamespace(name="lmstudio"), model_id=OLD)
    assert LiteTUI._model_disagrees_words(app, NEW) == "Selected model disagrees with owned agent authority"


# ── the real app's header, and its picture ───────────────────────────────────

@pytest.mark.asyncio
async def test_pilot_the_header_changes_the_moment_model_picks():
    from _owned_seat import owned_app

    a = owned_app()
    a._connect = lambda: None
    a.convo_dir = None
    a.skills = []
    a.backend = SimpleNamespace(name="basalt", label="Basalt")
    a.model_rows = {OLD: SimpleNamespace(key=OLD, loaded=True)}
    a.available_models = [OLD]
    a._model_id = OLD
    async with a.run_test(size=(140, 30)) as pilot:
        a.update_header()
        await pilot.pause()
        assert a.sub_title.split(" · ")[:2] == ["Basalt", f"{OLD} (ready)"]
        model_switch._record_engine_pick(a, NEW)
        await pilot.pause()
        assert a.sub_title.split(" · ")[1] == f"{NEW} (not loaded; {OLD} serving)"
        assert a._agent_session.authority.model == NEW, "the seat publishes the pick as its chosen model"
        if where := os.environ.get("LITETUI_HEADER_SHOTS"):
            Path(where).mkdir(parents=True, exist_ok=True)
            a.save_screenshot(filename="header_after_model_pick.svg", path=where)
