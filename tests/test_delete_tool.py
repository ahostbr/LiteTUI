"""The `delete` tool (Ryan 2026-12-10): the ONE sanctioned removal path, and
the rule that EVERY call asks the human first — in every profile, autonomous
included, and no standing rule silences it (T1461 ruling (c)).

The door is exercised through a FakeApp with a real event loop in a thread,
the same rig test_gpu_job.py uses, so the worker-thread bridge is measured and
not asserted about. NO real modal, NO real filesystem outside tmp_path.
"""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from litetui import tool_policy
from litetui.plugins import PLUGIN_LOAD_ORDER
from litetui.plugins import delete_plugin as dp


class FakeApp:
    """The app surface run() touches: the loop, the profile and the door."""

    def __init__(self, loop, events, decision="approve", profile=None):
        self._loop = loop
        self.is_running = True
        self._active_tool_profile = profile
        self.decision = decision
        self.events = events
        self.door_calls = []

    def run_worker(self, work, name="", **kw):
        return self._loop.call_soon_threadsafe(lambda: asyncio.ensure_future(work()))

    async def _authorize_action(self, name, args, policy, *, profile=None, **kw):
        self.events.append("door")
        self.door_calls.append({"name": name, "args": dict(args), "profile": profile,
                                "policy": policy})
        if self.decision == "approve":
            return None
        return (f"[denied] {self.decision}", False)


@pytest.fixture
def loop():
    lp = asyncio.new_event_loop()
    th = threading.Thread(target=lp.run_forever, daemon=True)
    th.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    th.join(timeout=5)
    lp.close()


def test_delete_is_in_the_load_order_after_gpu_job():
    order = PLUGIN_LOAD_ORDER
    assert "litetui.plugins.delete_plugin" in order
    assert order.index("litetui.plugins.delete_plugin") > order.index("litetui.plugins.gpu_job_plugin")


def test_autonomous_is_asked_with_the_exact_paths(loop, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    events: list = []
    app = FakeApp(loop, events, decision="approve", profile=tool_policy.AUTONOMOUS)
    res = dp.run({"paths": [str(victim)]}, app)
    assert "removed" in res
    assert not victim.exists()
    assert len(app.door_calls) == 1
    call = app.door_calls[0]
    assert call["name"] == "delete"
    assert call["args"]["paths"] == [str(victim)]
    assert call["profile"] == tool_policy.INTERACTIVE  # the enriched door forces the question


def test_autonomous_denial_leaves_the_file_alone(loop, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    app = FakeApp(loop, [], decision="deny", profile=tool_policy.AUTONOMOUS)
    res = dp.run({"paths": [str(victim)]}, app)
    assert res.startswith("[denied]")
    assert victim.is_file()


def test_interactive_and_strict_ask_once_at_the_standard_door(loop, tmp_path):
    # destructive_irreversible is in both confirm sets, so the host door
    # already asked; run() must NOT open a second question.
    for profile in (tool_policy.INTERACTIVE, tool_policy.STRICT):
        victim = tmp_path / f"victim-{profile}.txt"
        victim.write_text("x", encoding="utf-8")
        app = FakeApp(loop, [], decision="approve", profile=profile)
        res = dp.run({"paths": [str(victim)]}, app)
        assert "removed" in res
        assert app.door_calls == []


def test_a_standing_rule_never_silences_the_door(tmp_path):
    key = tool_policy.rule_key("delete", frozenset({tool_policy.DESTRUCTIVE_IRREVERSIBLE}))
    for profile in (tool_policy.INTERACTIVE, tool_policy.STRICT):
        decision = tool_policy.evaluate(
            profile, dp.DELETE_POLICY, {"paths": [str(tmp_path / "x")]}, tmp_path,
            tool_name="delete", always_allow=frozenset({key}))
        assert decision.action == tool_policy.CONFIRM, profile


def test_directory_without_recursive_is_an_error_not_a_surprise(loop, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "f.txt").write_text("x", encoding="utf-8")
    app = FakeApp(loop, [], profile=tool_policy.STRICT)
    res = dp.run({"paths": [str(tree)]}, app)
    assert "not recursive" in res
    assert tree.is_dir()
    res = dp.run({"paths": [str(tree)], "recursive": True}, app)
    assert "removed (recursive)" in res
    assert not tree.exists()


def test_bad_arguments_never_reach_the_door(loop, tmp_path):
    app = FakeApp(loop, [], profile=tool_policy.STRICT)
    assert "[error]" in dp.run({}, app)
    assert "[error]" in dp.run({"paths": []}, app)
    assert "[error]" in dp.run({"paths": [""]}, app)
    assert "[error]" in dp.run({"paths": "not-a-list"}, app)


def test_no_event_loop_fails_closed(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    app = FakeApp(None, [], profile=tool_policy.AUTONOMOUS)
    res = dp.run({"paths": [str(victim)]}, app)
    assert "[error]" in res
    assert victim.is_file()