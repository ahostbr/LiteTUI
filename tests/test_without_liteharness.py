"""A person's LiteTUI on a PC without LiteHarness answers. In 2.0.0 it said "sending is disabled" there."""
import asyncio
from types import SimpleNamespace

import pytest
from _owned_seat import owned_app

from litetui import app as app_module
from litetui import harness, settings
from litetui.agent_launch_context import ordinary


@pytest.fixture
def no_liteharness(monkeypatch):
    monkeypatch.setattr(harness, "harness_disabled", lambda: False)
    monkeypatch.setattr(harness, "liteharness_command", lambda: None)
    monkeypatch.setattr(harness, "_liteharness_exe", lambda: None)


def _seat_app(tmp_path, spawned):
    cfg = settings.Settings()
    cfg.default_model = "fixture-model"
    calls = []
    seat = SimpleNamespace(registered=False, error="launcher not found")
    seat.register = lambda: calls.append("register") or False
    return calls, SimpleNamespace(
        _agent_session=ordinary(tmp_path, cfg), seat=seat, _rpc=False, _spawned_marker=spawned,
        _owned_registration_lock=asyncio.Lock(), _owned_launch_error=None, _cli_launch_error=None,
        store=SimpleNamespace(release=lambda: None))


def test_nothing_blocks_a_message(tmp_path, no_liteharness):
    calls, app = _seat_app(tmp_path, spawned=False)
    try:
        assert asyncio.run(app_module.LiteTUI._register_owned_startup(app)) is True
        assert calls == [] and app._owned_launch_error is None
    finally:
        app._agent_session.release()


def test_a_seat_that_liteharness_started_still_needs_it(tmp_path, no_liteharness):
    calls, app = _seat_app(tmp_path, spawned=True)
    assert asyncio.run(app_module.LiteTUI._register_owned_startup(app)) is False
    assert calls == ["register"] and "registration blocked" in app._owned_launch_error


def test_with_liteharness_a_failed_registration_still_blocks(tmp_path, monkeypatch, no_liteharness):
    monkeypatch.setattr(harness, "liteharness_command", lambda: ["liteharness"])
    calls, app = _seat_app(tmp_path, spawned=False)
    try:
        assert asyncio.run(app_module.LiteTUI._register_owned_startup(app)) is False
        assert calls == ["register"]
    finally:
        app._agent_session.release()


@pytest.mark.parametrize("model", ["a-model", ""])  # "": a new PC, no model chosen yet
def test_the_window_says_nothing_about_a_fleet(monkeypatch, no_liteharness, model):
    monkeypatch.setattr(app_module, "_INBOX_SETTLE_S", 0)
    said = []

    async def body():
        app = owned_app()
        app.available_models = [model] if model else []
        if model:
            app.model_id = model
        app._connect = app._fetch_ctx_window = lambda: None
        app._spawned_marker = False
        app._connect_settled = True  # asked and got its answer: no server, or this list
        app._system = lambda text, *a, **k: said.append(str(text))
        async with app.run_test(size=(120, 40)) as pilot:
            for _ in range(60):
                await pilot.pause(0.05)
                if getattr(app, "_alone", False):
                    break
            assert app._alone and not app.seat.registered
            assert app._owned_launch_error is None

    asyncio.run(body())
    assert not [line for line in said if "registration" in line or "fleet" in line or "harness seat" in line], said
