"""Preferred model language (Ryan, 2026-12-04): "add a prefered language setting, that asks the model to output in said
language if it can to its system prompt for all thinking and output responses. on first load of a brand new litetui
instance thats never run on that machine it must ask the lang. leave all GUI english".

Persistence is stubbed in every test here: nothing may write the real settings file.
"""
from __future__ import annotations

import asyncio
import dataclasses
import sys

import pytest
from _owned_seat import owned_app

from litetui import app as app_mod
from litetui import paths, settings_runtime
from litetui.language_dialog import LanguageScreen, language_line
from litetui.user_name_dialog import UserNameScreen


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    saved = []
    monkeypatch.setattr(settings_runtime, "persist_or_raise", lambda app, s, **k: saved.append(dataclasses.replace(s)))
    return saved


def make_app(**settings):
    a = owned_app()
    a.available_models = ["a-model"]
    a.model_id = "a-model"
    a._connect = lambda: None
    a._fetch_ctx_window = lambda: None
    for k, v in settings.items():
        setattr(a.settings, k, v)
    return a


def _brand_new_terminal(monkeypatch):
    monkeypatch.delenv("LITETUI_TEST_USER_NAME_ASKED", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(app_mod.LiteTUI, "_hosted_seat", lambda self: False)


# ── the system-prompt line ───────────────────────────────────────────────────

def test_the_line_names_the_language_for_thinking_and_answers():
    line = language_line("Español")
    assert "reasoning (your thinking) and all of your answers in Español, if you can" in line
    assert language_line("") == "" and language_line("   ") == ""


def test_a_set_language_is_in_the_system_prompt_and_blank_adds_nothing():
    a = make_app(user_name_asked=True, preferred_language="Deutsch")
    assert language_line("Deutsch") in a._compose_system_text()
    b = make_app(user_name_asked=True, preferred_language="")
    assert "if you can. Do not switch to another language" not in b._compose_system_text()


def test_english_adds_the_line_too():
    """The line is what keeps a model from drifting into another language (the Qwen4 Han-character leak)."""
    a = make_app(user_name_asked=True, preferred_language="English")
    assert "all of your answers in English" in a._compose_system_text()


def test_changing_it_in_settings_reaches_the_next_request():
    async def body():
        a = make_app(user_name_asked=True, preferred_language="")
        async with a.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            a._on_settings_saved(dataclasses.replace(a.settings, preferred_language="Français"))
            await pilot.pause()
            assert "all of your answers in Français" in a.conversation[0]["content"]
    asyncio.run(body())


# ── the first run ────────────────────────────────────────────────────────────

def test_a_brand_new_install_asks_after_the_name_and_saves_it(monkeypatch, _isolated):
    _brand_new_terminal(monkeypatch)

    async def body():
        a = make_app(user_name_asked=False, preferred_language="")
        async with a.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert isinstance(a.screen, UserNameScreen), "the name is asked first"
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(a.screen, LanguageScreen), "then the language"
            box = a.screen.query_one("#language-input")
            box.value = "Português"
            await pilot.press("enter")
            await pilot.pause()
            assert a.settings.preferred_language == "Português"
            assert _isolated and _isolated[-1].preferred_language == "Português", "saved machine-wide"
            assert "all of your answers in Português" in a.conversation[0]["content"]
    asyncio.run(body())


def test_escape_on_the_language_keeps_english(monkeypatch):
    _brand_new_terminal(monkeypatch)

    async def body():
        a = make_app(user_name_asked=False, preferred_language="")
        async with a.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("escape")      # the name
            await pilot.pause()
            await pilot.press("escape")      # the language
            await pilot.pause()
            assert a.settings.preferred_language == "English"
    asyncio.run(body())


def test_an_install_that_has_run_before_is_not_asked(monkeypatch):
    _brand_new_terminal(monkeypatch)

    async def body():
        a = make_app(user_name_asked=True, preferred_language="")
        async with a.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert not isinstance(a.screen, LanguageScreen)
            assert a.settings.preferred_language == ""
    asyncio.run(body())


def test_a_first_run_with_no_one_to_ask_uses_english_for_the_session_and_saves_nothing(monkeypatch, _isolated):
    monkeypatch.delenv("LITETUI_TEST_USER_NAME_ASKED", raising=False)
    monkeypatch.setattr(app_mod.LiteTUI, "_should_ask_user_name", lambda self: False)   # --rpc / hosted / no tty
    said = []

    async def body():
        a = make_app(user_name_asked=False, preferred_language="")
        a._system = lambda msg, *x, **k: said.append(str(msg))
        async with a.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert not isinstance(a.screen, LanguageScreen), "a headless first run must not block"
            assert a.settings.preferred_language == "", "nothing saved: a person's first run still asks"
            assert "all of your answers in English" in a._compose_system_text()
    asyncio.run(body())
    assert any(s.startswith("Model language: English for this session") for s in said), said
    assert not any(s.preferred_language for s in _isolated)


# ── the first run says what the authority level means ────────────────────────

def _first_start_lines(**settings):
    said = []

    async def body():
        a = make_app(preferred_language="", **settings)
        a._system = lambda msg, *x, **k: said.append(str(msg))
        async with a.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
    asyncio.run(body())
    return [s for s in said if s.startswith("Authority is ")]


def test_a_first_start_says_what_autonomous_means_and_how_to_change_it(monkeypatch):
    _brand_new_terminal(monkeypatch)
    said = _first_start_lines(user_name_asked=False)
    assert len(said) == 1, said
    assert said[0].startswith("Authority is autonomous: ") and "without asking you" in said[0]
    assert "delete tool always asks" in said[0]
    assert "Shift+Tab" in said[0]


def test_a_later_start_does_not_repeat_the_authority_line(monkeypatch):
    _brand_new_terminal(monkeypatch)
    assert _first_start_lines(user_name_asked=True) == []


def test_a_level_that_asks_needs_no_authority_line(monkeypatch):
    _brand_new_terminal(monkeypatch)
    monkeypatch.setattr(app_mod.tool_policy, "stops_you", lambda name: True)
    assert _first_start_lines(user_name_asked=False) == []
