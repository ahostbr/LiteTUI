"""Litebench mode inside the app: the tool list and the one prompt."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from litetui import app as app_mod
from litetui import litebench_mode
from litetui.plugins import PluginRegistry


def spec(name):
    return {"type": "function", "function": {"name": name, "description": name, "parameters": {}}}


def registry():
    r = PluginRegistry()
    ran = []
    for name in ("one", "two"):
        r.add_tool("t", spec(name), lambda args, name=name: ran.append(name))
    r.add_dynamic("t", lambda: [spec("three"), spec("four")], lambda name: None)
    return r, ran


def offered(r):
    return [s["function"]["name"] for s in r.tool_specs()]


def test_only_the_allowed_tools_are_offered_static_and_dynamic():
    r, _ = registry()
    assert offered(r) == ["one", "two", "three", "four"]  # no list, no limit
    r.tools_allowed = lambda: frozenset({"two", "three"})
    assert offered(r) == ["two", "three"]
    r.defer_dynamic = True
    assert offered(r) == ["two"] and [s["function"]["name"] for s in r.deferred_specs()] == ["three"]
    r.tools_allowed = lambda: frozenset()
    assert offered(r) == []


def app_with(bench, tools=None):
    a = app_mod.LiteTUI.__new__(app_mod.LiteTUI)
    a.__dict__.update(_bench=bench, _rpc=False, settings=SimpleNamespace(tools_disabled=[]), _agent_session=None)
    app_mod.LiteTUI.tools_enabled.fset(a, True) if isinstance(
        getattr(app_mod.LiteTUI, "tools_enabled", None), property) else a.__dict__.update(tools_enabled=True)
    a.plugins = tools
    return a


def test_a_tool_outside_the_list_does_not_run_even_when_the_model_names_it():
    r, ran = registry()
    a = app_with(SimpleNamespace(tools_allow=frozenset({"two"})), r)
    text, ok = asyncio.run(a._execute_tool_door("one", {}))
    assert not ok and "unknown tool" in text
    assert ran == []


def test_the_compaction_prompt_keeps_the_summary_and_drops_the_memory():
    """On the real file: reword its "STEP 2" or its last line, and `compact_prompt` has to follow."""
    from litetui.app import COMPACT_PROMPT
    short = litebench_mode.compact_prompt(COMPACT_PROMPT)
    assert all(part in short for part in ("You are about to lose", "## Goal", "## Next Steps", "<modified-files>"))
    assert not any(part in short for part in ("STEP", "PERSIST, ", "memory.md", "handoff.md", "DO NOT CONTINUE"))


@pytest.mark.parametrize("prompt", ["Sum it up.\n\nShort.", "Sum up.\n\nSTEP 2 \N{EM DASH} now", "Go.\n\nDO NOT CONTINUE"])
def test_a_reworded_compaction_prompt_is_used_whole(prompt):
    assert litebench_mode.compact_prompt(prompt) == prompt


def test_missing_tools_are_named():
    bench = SimpleNamespace(tools_allow=frozenset({"one", "nine", "eight"}))
    assert litebench_mode.missing_tools(bench, [spec("one"), spec("two")]) == ["eight", "nine"]


def test_whatever_is_in_the_conversation_one_system_message_is_sent():
    bench = SimpleNamespace(system_prompt="BENCH")
    a = app_with(bench)
    a.conversation = [{"role": "system", "content": "LiteTUI's own", "litetui_prompt_owner": 1},
                      {"role": "user", "content": "hi"}, {"role": "system", "content": "a late notice"},
                      {"role": "assistant", "content": "hello"}]
    assert a._request_messages() == [{"role": "system", "content": "BENCH"}, {"role": "user", "content": "hi"},
                                     {"role": "assistant", "content": "hello"}]
    assert a._compose_system_text() == "BENCH"
