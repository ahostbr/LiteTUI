"""Prompt-only subagent guards (Claude Sentinel's card, 2026-12-07).

Incident: a local child model fabricated an entire macOS tool transcript
("**Tool call:" / "**toolResult:" blocks with ls output, uname, durationMs)
from training-data patterns, and the parent seat reported it as a real
foreign-host run. Guard (a): every child request carries a no-tools system
line. Guard (b): a reply that still carries tool blocks is flagged in the
tool result - and therefore in output/tasks/<id>.log - as "model-written,
not executed".
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from litetui import subagent_dispatch as dispatch
from litetui import tasks as tasks_mod

FAKE_TRANSCRIPT = (
    "**Tool call: bash**\n"
    "command: uname -a\n"
    "durationMs: 12\n"
    "\n"
    "**toolResult:**\n"
    "Darwin fake-host 25.0.0\n"
)


class TestNoToolsLine:
    def test_note_names_the_contract(self):
        assert "NO tools" in dispatch.NO_TOOLS_NOTE
        assert "**Tool call:" in dispatch.NO_TOOLS_NOTE
        assert "toolResult" in dispatch.NO_TOOLS_NOTE

    def test_inserted_as_system_head_when_caller_sent_none(self):
        out = dispatch._with_no_tools_note([{"role": "user", "content": "hello"}])
        assert out[0] == {"role": "system", "content": dispatch.NO_TOOLS_NOTE}
        assert out[1] == {"role": "user", "content": "hello"}

    def test_appended_to_the_callers_system_message(self):
        out = dispatch._with_no_tools_note([
            {"role": "system", "content": "You are a pirate"},
            {"role": "user", "content": "hello"},
        ])
        assert out[0]["role"] == "system"
        assert out[0]["content"].startswith("You are a pirate")
        assert dispatch.NO_TOOLS_NOTE in out[0]["content"]
        assert out[1] == {"role": "user", "content": "hello"}

    def test_blank_system_content_gets_the_note_only(self):
        out = dispatch._with_no_tools_note([{"role": "system", "content": "   "}])
        assert out[0]["content"] == dispatch.NO_TOOLS_NOTE

    def test_empty_or_missing_messages_get_the_note_alone(self):
        only = [{"role": "system", "content": dispatch.NO_TOOLS_NOTE}]
        assert dispatch._with_no_tools_note([]) == only
        assert dispatch._with_no_tools_note(None) == only

    def test_caller_messages_are_never_mutated(self):
        plain = [{"role": "user", "content": "hello"}]
        dispatch._with_no_tools_note(plain)
        assert plain == [{"role": "user", "content": "hello"}]
        with_system = [{"role": "system", "content": "be brief"}]
        dispatch._with_no_tools_note(with_system)
        assert with_system == [{"role": "system", "content": "be brief"}]

    def test_complete_child_puts_the_note_on_the_wire(self, monkeypatch):
        captured = {}

        async def ready(model):
            pass

        async def execute(backend, payload):
            captured["payload"] = payload
            return {"choices": [{"message": {"content": "answer"}}], "usage": {}}

        monkeypatch.setattr(dispatch, "resolve_route",
                            lambda app, model: {"backend": "fakechild", "model": "child"})
        monkeypatch.setattr(dispatch, "service_for", lambda app: SimpleNamespace(root="."))
        monkeypatch.setattr(dispatch, "load",
                            lambda root: SimpleNamespace(backend=None, default_model=None))
        monkeypatch.setattr(dispatch, "make_backend",
                            lambda settings: SimpleNamespace(name="fakechild",
                                                             ensure_chat_ready=ready))
        monkeypatch.setattr(dispatch, "_execute", execute)

        caller = [{"role": "user", "content": "hello"}]
        result = dispatch.complete_child(SimpleNamespace(), {"messages": caller})

        assert result["choices"][0]["message"]["content"] == "answer"
        messages = captured["payload"]["messages"]
        assert messages[0]["role"] == "system"
        assert dispatch.NO_TOOLS_NOTE in messages[0]["content"]
        assert messages[-1]["content"] == "hello"
        # The caller's own list is untouched - dispatch works on a copy.
        assert caller == [{"role": "user", "content": "hello"}]


def _app():
    return SimpleNamespace(model_id="parent-model",
                           settings=SimpleNamespace(compact_max_tokens=12288))


@pytest.fixture
def fake_child(monkeypatch):
    """Replace the dispatch boundary; the plugin imports it lazily per call."""
    def apply(content):
        def complete(_app, payload, *, explicit_model=None, explicit_backend=None):
            return {"choices": [{"message": {"content": content}}],
                    "usage": {"completion_tokens": 5},
                    "backend": "lmstudio", "model": "child-model"}
        monkeypatch.setattr(dispatch, "complete_child", complete)
    return apply


class TestModelWrittenFlag:
    def _run(self, fake_child, content):
        from litetui.plugins.subagent_plugin import _make_runner
        fake_child(content)
        return _make_runner(_app())({"prompt": "work"})

    def test_fabricated_transcript_is_flagged(self, fake_child):
        result = self._run(fake_child, FAKE_TRANSCRIPT)
        assert result.startswith("[note: model-written, not executed")
        # The reply text survives untouched - the flag annotates, it does not edit.
        assert "**Tool call: bash**" in result
        assert "durationMs: 12" in result
        # The token footer stays the last line.
        assert result.endswith("[subagent \u00b7 5 tokens \u00b7 model child-model]")

    def test_toolresult_alone_is_flagged(self, fake_child):
        result = self._run(fake_child, "before toolResult: whatever after")
        assert result.startswith("[note: model-written, not executed")

    def test_detection_is_case_insensitive(self, fake_child):
        result = self._run(fake_child, "**tool call: read**")
        assert "[note: model-written, not executed" in result

    def test_plain_reply_is_not_flagged(self, fake_child):
        result = self._run(fake_child, "Summary: it works")
        assert "[note:" not in result
        assert result.startswith("Summary: it works")

    def test_flag_lands_in_the_task_log_verbatim(self, fake_child):
        # The log is the tool's return string, written by tasks.finish - the
        # flag must be in the string itself, not only in the live reply.
        result = self._run(fake_child, FAKE_TRANSCRIPT)
        task = tasks_mod.Task(id="t-no-tools", tool="subagent", label="test",
                              convo_id="", started=0.0)
        with tempfile.TemporaryDirectory() as root:
            tasks_mod.finish(task, result, True, root)
            logged = Path(task.log).read_text(encoding="utf-8")
        assert "model-written, not executed" in logged
        assert "**Tool call: bash**" in logged