"""A customer's first hour: no model server is running, or the address is nonsense.

2.0.1 and 2.0.2 before this test ended with a traceback on /settings (the model list
raised inside the screen's own opening). Every engine a person can pick must still start,
open every settings page and answer /model.
"""
import os
import re
import subprocess

import pytest
from textual.widgets import TabbedContent, TabPane

from _owned_seat import owned_app
from litetui import settings as settings_mod
from litetui.picker import PickerBody
from litetui.plugins import model_switch
from litetui.settings_screen import SettingsBody

BACKENDS = ("lmstudio", "llamacpp", "ninfer", "strata", "basalt", "custom")
ADDRESSES = ("http://127.0.0.1:9", "not an address")


def _no_engine_may_start(monkeypatch):
    real = subprocess.Popen.__init__

    def guarded(self, args, *a, **k):
        first = args if isinstance(args, str) else str(args[0])
        name = os.path.basename(first).lower()
        assert not re.search(r"llama|ninfer|strata|basalt|^lms(\.exe)?$", name), f"started an engine: {args}"
        real(self, args, *a, **k)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


def _nowhere(backend="lmstudio", address=ADDRESSES[0]):
    """Every engine's address points at nothing: the defaults would reach servers that run on the developer's PC."""
    settings_mod.save(settings_mod.Settings(
        backend=backend, lm_host=address, llama_host=address, ninfer_host=address, strata_host=address,
        basalt_host=address, custom_base_url=address, llama_attach_hosts=[]))


def _new_customer_with_nothing_serving(monkeypatch):
    """A profile that was never used (a saved settings file would count as use), every address dead."""
    real_load = settings_mod.load

    def load(*a, **k):
        cfg = real_load(*a, **k)
        cfg.lm_host = cfg.llama_host = cfg.ninfer_host = cfg.strata_host = cfg.basalt_host = ADDRESSES[0]
        cfg.llama_attach_hosts = []
        return cfg

    monkeypatch.setattr(settings_mod, "load", load)


def _find(app, kind):
    for node in (app.screen, app):
        found = node.query(kind)
        if found:
            return found.first()
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ADDRESSES)
@pytest.mark.parametrize("backend", BACKENDS)
async def test_every_page_opens_with_nothing_serving(backend, address, monkeypatch):
    _no_engine_may_start(monkeypatch)
    monkeypatch.setenv("LITETUI_BACKEND", backend)
    monkeypatch.delenv("LITETUI_LM_HOST", raising=False)
    monkeypatch.delenv("LITETUI_LLAMA_HOST", raising=False)
    _nowhere(backend, address)

    app = owned_app(real_effects=("model_list", "readiness"))
    async with app.run_test(size=(150, 48)) as pilot:
        await pilot.pause(0.5)
        app._handle_command("/settings")
        await pilot.pause(0.5)
        body = _find(app, SettingsBody)
        assert body is not None, "/settings did not open"
        tabs = body.query_one(TabbedContent)
        pages = [page.id for page in body.query(TabPane)]
        assert len(pages) > 8, pages
        for page in pages:
            tabs.active = page
            await pilot.pause(0.1)
        await pilot.press("escape")
        await pilot.pause(0.3)
        app._handle_command("/model")
        await pilot.pause(1.0)
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert app.is_running


@pytest.mark.asyncio
async def test_a_new_customer_with_no_server_gets_the_engine_list_from_backend(monkeypatch):
    _no_engine_may_start(monkeypatch)
    monkeypatch.delenv("LITETUI_BACKEND", raising=False)
    monkeypatch.setattr(model_switch, "_first_rows", lambda app: ([], []))  # nothing found on this PC
    _new_customer_with_nothing_serving(monkeypatch)

    app = owned_app(plain=True, real_effects=("model_list", "readiness"))
    async with app.run_test(size=(150, 48)) as pilot:
        async def box():
            for _ in range(200):
                if _find(app, PickerBody) is not None:
                    return _find(app, PickerBody)
                await pilot.pause(0.1)

        first = await box()
        assert first is not None
        await pilot.pause(0.5)
        await pilot.click(first.query_one("OptionList"), offset=(3, 0))  # "Look again", with the mouse
        await pilot.pause(0.5)
        assert await box() is not None, "Look again did not ask again"
        await pilot.press("escape")
        await pilot.pause(0.5)
        await pilot.click("#message-input")
        await pilot.press(*"/backend", "enter")
        await pilot.pause(1.0)
        listed = _find(app, PickerBody)
        assert listed is not None, f"no list; on screen: {type(app.screen).__name__}"
        assert listed.query_one("OptionList").option_count > 4


@pytest.mark.asyncio
async def test_after_cancel_in_settings_typing_reaches_the_message_box(monkeypatch):
    _no_engine_may_start(monkeypatch)
    _nowhere()  # an LM Studio user whose server is off
    app = owned_app(real_effects=("model_list", "readiness"))
    async with app.run_test(size=(150, 48)) as pilot:
        await pilot.pause(0.5)
        await pilot.click("#message-input")
        await pilot.press(*"/settings", "enter")
        for _ in range(100):
            if _find(app, SettingsBody) is not None:
                break
            await pilot.pause(0.1)
        await pilot.click("#set-cancel")
        await pilot.pause(0.8)
        await pilot.press(*"hello")
        assert app.query_one("#message-input").value == "hello", getattr(app.focused, "id", app.focused)
