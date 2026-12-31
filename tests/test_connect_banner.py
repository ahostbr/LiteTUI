"""What `_connect` does when the listing has, or lacks, the model the window wants.

A saved model the backend no longer lists is said in one sentence and never replaced
(Ryan 2026-12-30; before that the first loaded or listed model was taken).
"""

from __future__ import annotations

import asyncio
import uuid
from copy import deepcopy
from types import SimpleNamespace

import pytest
from _owned_seat import owned_app

from litetui import app as app_mod
from litetui import llm_backend, paths, settings_runtime
from litetui.plugins.model_switch import switch_model
from litetui.settings import Settings
from litetui.settings_service import SettingsService

# ── fakes ──────────────────────────────────────────────────────────────────

class _FakeBackend:
    """Serves a fixed listing. No process, no socket, no catalog sync."""

    name = "lmstudio"

    def __init__(self, rows: list[llm_backend.ModelRow], name: str = "lmstudio"):
        self._rows = rows
        self.name = self.label = name

    def set_settings(self, settings) -> None:
        self.settings = settings

    def shutdown(self) -> None:
        pass

    def base_url(self) -> str:
        return "http://localhost:1234/v1"

    def host(self) -> str:
        return "localhost:1234"

    async def ensure_running(self) -> str:
        return "ok"

    async def list_models(self) -> list[llm_backend.ModelRow]:
        return list(self._rows)

    def request_overrides(self, key):
        return {}


def _rows(*specs: tuple[str, bool]) -> list[llm_backend.ModelRow]:
    return [
        llm_backend.ModelRow(key=k, path=None, source="server", loaded=loaded)
        for k, loaded in specs
    ]


def _app(
    rows, *, model_id: str = "", initial_model: str | None = None, **settings
) -> app_mod.LiteTUI:
    # An owned agent's model IS its default model, so a "default" the listing may
    # not serve is the agent's authority; there is no separate unchosen pick.
    a = owned_app(initial_model=initial_model or settings.get("default_model"))
    a.settings = Settings(**settings)
    a.backend = _FakeBackend(rows)
    # Backing field: the property setter would publish this as the agent's model,
    # which is the very default these tests need to stay unserved.
    a._model_id = model_id
    a.said: list[str] = []
    a._system = lambda msg, *x, **k: a.said.append(str(msg))
    a._update_header = lambda: None      # not part of the pick
    a._fetch_ctx_window = lambda: None   # would talk to a server
    return a


async def _connect(a, pilot) -> None:
    """Wait out the connect that `on_mount` already started.

    Deliberately does NOT call `_connect()` again: `on_mount` fires it at boot,
    and a second call in the same exclusive "init" group races the first —
    which showed up here as the banner being emitted twice. Boot is also the
    path a user actually takes.
    """
    for _ in range(40):
        await pilot.pause()
        await asyncio.sleep(0.01)
        if any("Connected — model:" in s or "Could not connect" in s
               or "No chat model available" in s for s in a.said):
            break


# ── 1-3. a saved model the listing lacks is never swapped (Ryan 2026-12-30) ──

@pytest.mark.asyncio
@pytest.mark.parametrize("specs, surviving", [
    ((("cold/first", False), ("warm/second", True)), ""),
    ((("alpha/one", True), ("beta/two", True)), "beta/two"),
    ((("only/one", False),), ""),
])
async def test_a_missing_saved_model_is_said_and_never_swapped(specs, surviving):
    a = _app(_rows(*specs), model_id=surviving, default_model="ghost/not-served")
    async with a.run_test() as pilot:
        for _ in range(60):
            await pilot.pause()
            await asyncio.sleep(0.01)
            if a._connect_settled:
                break
        saved = a._agent_session.authority.model

    assert a.model_id == ""
    assert saved == "ghost/not-served"
    assert [s for s in a.said if "is not in" in s] == [
        "ghost/not-served is not in lmstudio's list. Choose a model with /model."]
    assert not [s for s in a.said if "Connected — model:" in s]

# ── 4. control: a default that IS served prints nothing ────────────────────

@pytest.mark.asyncio
async def test_no_banner_when_the_default_is_being_served():
    a = _app(
        _rows(("cold/first", False), ("kept/default", True)),
        default_model="kept/default",
    )
    async with a.run_test() as pilot:
        await _connect(a, pilot)

    assert a.model_id == "kept/default"
    assert not [s for s in a.said if "is not being served" in s], (
        "a served default must print no banner at all"
    )


@pytest.mark.asyncio
async def test_explicit_launch_model_beats_pin_on_fresh_connect_and_banner():
    a = _app(
        _rows(("pinned/default", True), ("explicit/model", True)),
        initial_model="explicit/model",
        default_model="pinned/default",
        pin_default_model=True,
    )
    async with a.run_test() as pilot:
        await _connect(a, pilot)

    assert a.model_id == "explicit/model"
    assert "Connected — model: explicit/model" in a.said
    assert "Connected — model: pinned/default" not in a.said


@pytest.mark.asyncio
async def test_explicit_launch_model_survives_reconnect_with_pin():
    a = _app(
        _rows(("pinned/default", True), ("explicit/model", True)),
        initial_model="explicit/model",
        default_model="pinned/default",
        pin_default_model=True,
    )
    async with a.run_test() as pilot:
        await _connect(a, pilot)
        a.said.clear()
        a.connect()
        await _connect(a, pilot)

    assert a.model_id == "explicit/model"
    assert "Connected — model: explicit/model" in a.said


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param("backend-change", id="backend-change"),
        pytest.param("engine-toggle", id="engine-toggle"),
    ],
)
async def test_explicit_model_survives_connection_replacement(
    replacement, tmp_path, monkeypatch
):
    """Drive the real backend-change and codex-engine-toggle preparation."""
    rows = _rows(("pinned/default", True), ("explicit/model", True))
    a = _app(
        rows,
        initial_model="explicit/model",
        default_model="pinned/default",
        pin_default_model=True,
    )
    service = SettingsService(paths.data_root(), agent_session=a._agent_session)
    convo_id = str(uuid.uuid4())
    snapshot = service.create_conversation(convo_id)
    a._settings_service = service
    a.convo_dir = a._agent_session.conversation_directory(convo_id)
    a.settings = deepcopy(snapshot.effective)
    a.settings.default_model = "pinned/default"
    a.settings.pin_default_model = True
    a.settings.backend = "lmstudio"
    a.settings.codex_native_engine = False

    target = deepcopy(a.settings)
    if replacement == "backend-change":
        target.backend = "codex"
        # An owned app's authority backend is an invocation value; the saved change
        # that moves the backend retires it first (settings_runtime.retire_invocation).
        settings_runtime.retire_invocation(a, target, {"backend"})
    else:
        target.codex_native_engine = True
    monkeypatch.setattr(
        service,
        "snapshot",
        lambda _cid: SimpleNamespace(effective=deepcopy(target)),
    )
    monkeypatch.setattr(
        llm_backend,
        "make_backend",
        lambda settings: _FakeBackend(rows, name=settings.backend),
    )

    async with a.run_test() as pilot:
        await _connect(a, pilot)
        a.said.clear()
        settings_runtime.prepare_reconnect(a)
        assert a.model_id == "", "replacement must clear the old catalog selection"
        a.connect()
        await _connect(a, pilot)
        authority_model = a._agent_session.authority.model

    if replacement == "backend-change":
        # Ryan 2026-10-24: a backend switch clears the model; the old id names nothing there.
        assert a.model_id == ""
        assert authority_model is None
        assert "No model chosen for codex. Use /model to choose one." in a.said
    else:
        assert a.model_id == "explicit/model"
        assert "Connected — model: explicit/model" in a.said


@pytest.mark.asyncio
async def test_connect_never_persists_pin_over_explicit_launch_model():
    a = _app(
        _rows(("pinned/default", True), ("explicit/model", True)),
        initial_model="explicit/model",
        default_model="pinned/default",
        pin_default_model=True,
    )
    remembered = []
    a._remember_for_this_convo = lambda key, value: remembered.append((key, value))
    async with a.run_test() as pilot:
        await _connect(a, pilot)

    assert a.model_id == "explicit/model"
    assert ("model", "pinned/default") not in remembered
    assert ("model", "explicit/model") not in remembered


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", [False, True])
async def test_user_model_pick_retires_launch_choice_before_reconnect(pin):
    rows = _rows(
        ("pinned/default", True),
        ("explicit/model", True),
        ("user/pick", True),
    )
    a = _app(
        rows,
        initial_model="explicit/model",
        default_model="pinned/default",
        pin_default_model=pin,
    )
    async with a.run_test() as pilot:
        await _connect(a, pilot)
        assert switch_model(a, "user/pick")
        a.said.clear()
        a.connect()
        await _connect(a, pilot)

    assert a._cli_initial_model is None
    assert a.model_id == "user/pick"
    assert "Connected — model: user/pick" in a.said


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param("backend-change", id="backend-change"),
        pytest.param("engine-toggle", id="engine-toggle"),
    ],
)
async def test_user_model_pick_survives_connection_replacement(
    replacement, tmp_path, monkeypatch
):
    rows = _rows(
        ("pinned/default", True),
        ("explicit/model", True),
        ("user/pick", True),
    )
    a = _app(
        rows,
        initial_model="explicit/model",
        default_model="pinned/default",
        pin_default_model=True,
    )
    service = SettingsService(paths.data_root(), agent_session=a._agent_session)
    convo_id = str(uuid.uuid4())
    snapshot = service.create_conversation(convo_id)
    a._settings_service = service
    a.convo_dir = a._agent_session.conversation_directory(convo_id)
    a.settings = deepcopy(snapshot.effective)
    a.settings.default_model = "pinned/default"
    a.settings.pin_default_model = True
    a.settings.backend = "lmstudio"
    a.settings.codex_native_engine = False
    target = deepcopy(a.settings)
    if replacement == "backend-change":
        target.backend = "codex"
        # An owned app's authority backend is an invocation value; the saved change
        # that moves the backend retires it first (settings_runtime.retire_invocation).
        settings_runtime.retire_invocation(a, target, {"backend"})
    else:
        target.codex_native_engine = True
    monkeypatch.setattr(
        service,
        "snapshot",
        lambda _cid: SimpleNamespace(effective=deepcopy(target)),
    )
    monkeypatch.setattr(
        llm_backend,
        "make_backend",
        lambda settings: _FakeBackend(rows, name=settings.backend),
    )

    async with a.run_test() as pilot:
        await _connect(a, pilot)
        assert switch_model(a, "user/pick")
        settings_runtime.prepare_reconnect(a)
        a.connect()
        await _connect(a, pilot)
        authority_model = a._agent_session.authority.model

    if replacement == "backend-change":
        assert a.model_id == ""  # a pick made on the old backend does not follow the switch
        assert authority_model is None
    else:
        assert a.model_id == "user/pick"


def test_send_time_residency_does_not_restore_retired_launch_model():
    app = SimpleNamespace(
        _cli_initial_model="explicit/model",
        model_id="user/pick",
        backend=SimpleNamespace(
            loaded_models=lambda: ["explicit/model", "user/pick"],
        ),
        settings=Settings(),
    )
    app_mod.LiteTUI.retire_cli_model(app, "user/pick")

    action, model, _reason = app_mod.LiteTUI._headless_model_decision(app)

    assert action == "ok"
    assert model == "user/pick"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine,picks", [("ninfer", True), ("strata", True), ("lmstudio", False)])
async def test_an_engine_backend_picks_its_one_served_model_after_a_backend_switch(engine, picks):
    """/model on NInfer/Strata/Xolotl chooses an artifact or config, never a model id, so a seat
    whose model a backend switch cleared could not finish choosing. An engine's served model IS
    the choice; every other backend still asks (Ryan 2026-10-24)."""
    a = _app(_rows(("served/model", True)), initial_model="x")
    a.backend = _FakeBackend(_rows(("served/model", True)), name=engine)
    auth = a._agent_session.authority
    a._agent_session.update_execution(backend=engine, model=None, thinking_level=auth.thinking_level)
    a._handle_command = lambda c: None
    async with a.run_test() as pilot:
        for _ in range(60):
            await pilot.pause()
            await asyncio.sleep(0.01)
            if any("Connected — model:" in s or "No model chosen" in s for s in a.said):
                break
        chosen = a._agent_session.authority.model
    assert (chosen == "served/model") is picks
    assert (a.model_id == "served/model") is picks
