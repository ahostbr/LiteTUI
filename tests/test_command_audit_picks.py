"""Ryan's slash-command audit answers, 2026-12-04 (Theater page litetui-cmd-audit-20261204, session rev 20),
as the command registry and the commands show them."""
from __future__ import annotations

import asyncio

import pytest
from _owned_seat import owned_app

from litetui import paths
from litetui.plugins import subagent_plugin


@pytest.fixture(autouse=True)
def _tmp_root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)


def make_app():
    a = owned_app()
    a.available_models = ["a-model"]
    a.model_id = "a-model"
    a._connect = lambda: None
    a._fetch_ctx_window = lambda: None
    return a


def test_clear_is_the_screen_command_and_reset_is_gone():
    """clear_name = "screen", note: "remove /reset only /new start a new convo"."""
    cmds = make_app().plugins.commands
    assert cmds["/clear"].tokens == ("/clear", "/clear-screen", "/clearscreen", "/cls")
    assert "/reset" not in cmds
    assert cmds["/new"].tokens == ("/new",)


def test_clear_keeps_the_conversation_and_new_starts_one():
    async def body():
        a = make_app()
        async with a.run_test(size=(120, 30)) as pilot:
            a._append({"role": "user", "content": "kept"})
            await pilot.pause()
            had = list(a.conversation)
            a._handle_command("/clear")
            await pilot.pause()
            assert a.conversation == had, "/clear must only clear the screen"
            a._handle_command("/new")
            await pilot.pause()
            assert not any(m.get("content") == "kept" for m in a.conversation)
    asyncio.run(body())


def test_one_palette_row_each_for_the_merged_doors():
    """scheduler = "one", subagent = "one", hygiene: palette rows for /resume /system /cron, hide /test-sidebar."""
    cmds = make_app().plugins.commands
    assert cmds["/cron"].palette == "Scheduler"
    assert cmds["/job"].palette is None and cmds["/calendar"].palette is None
    assert cmds["/subagent"].palette == "Subagent route"
    assert cmds["/subagent-set"].palette is None and cmds["/subagent-global"].palette is None
    assert cmds["/resume"].palette == "Resume conversation" and cmds["/resume"].help
    assert cmds["/system"].palette == "System prompt" and cmds["/system"].help
    assert cmds["/test-sidebar"].palette is None and not cmds["/test-sidebar"].help
    assert cmds["/keys"].handler is cmds["/help"].handler, "help_keys = merge: /keys is /help at the keys"


@pytest.mark.parametrize("arg,scope,route", [("global qwen", True, "qwen"), ("all qwen", True, "qwen"),
                                             ("this qwen", False, "qwen"), ("convo", False, "")])
def test_subagent_with_a_scope_word_goes_straight_to_that_scope(monkeypatch, arg, scope, route):
    seen = []
    monkeypatch.setattr(subagent_plugin, "_cmd_route", lambda app, a, global_default=False: seen.append((a, global_default)))
    subagent_plugin._cmd_subagent(object(), "/subagent", arg)
    assert seen == [(route, scope)]


def test_subagent_without_a_scope_asks_which_scope_first(monkeypatch):
    seen, picked = [], []
    monkeypatch.setattr(subagent_plugin, "_cmd_route", lambda app, a, global_default=False: seen.append((a, global_default)))
    monkeypatch.setattr(subagent_plugin, "pick", lambda app, title, rows, cb, **k: picked.append((title, rows, cb)))
    subagent_plugin._cmd_subagent(object(), "/subagent", "")
    (title, rows, cb), = picked
    assert title == "Subagent route for…" and [v for v, _l in rows] == ["this", "global"]
    cb("global")
    assert seen == [("", True)]
