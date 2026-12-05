"""A round that thinks and then stops (no answer, no tool call) is sent a continue.

Ryan, 2026-12-04: "we need to add a thinking stop without a reponse automatic continue to litetui". Before,
the round recorded nothing and the completion gate ran on "" and ended the turn: the seat sat idle with
its trace on screen. Now the loop says so in the transcript, appends a user-role continue and takes another
round, at most AUTO_CONTINUE_MAX (2) times in a row; `settings.auto_continue_after_thinking` turns it off.
"""
import asyncio
from types import SimpleNamespace

import pytest

from litetui import app as app_mod
from litetui import paths
from litetui.settings import Settings
from litetui.tool_policy import SHELL_POLICY


def _app():
    from test_compaction_ui import _app as owned_app

    app = owned_app()
    app._inbox_monitor = lambda: None
    return app


class _Fn:
    def __init__(self, name=None, arguments=None):
        self.name, self.arguments = name, arguments


class _TC:
    def __init__(self, index=0, id=None, name=None, arguments=None):
        self.index, self.id, self.function = index, id, _Fn(name, arguments)


class _Delta:
    def __init__(self, content=None, reasoning_content=None, tool_calls=None):
        self.content, self.reasoning_content, self.reasoning, self.tool_calls = content, reasoning_content, None, tool_calls


class _Chunk:
    def __init__(self, finish_reason=None, **kw):
        self.choices = [type("C", (), {"delta": _Delta(**kw), "finish_reason": finish_reason})()]
        self.usage = None


class _Stream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        self._it = iter(self._chunks)
        return self

    async def __anext__(self):
        await asyncio.sleep(0.01)          # a real first token is a round-trip away (see test_card_summary)
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration

    async def close(self):
        pass


def _thinks(finish="stop"):
    return _Stream([_Chunk(reasoning_content="Let me think about this."), _Chunk(finish_reason=finish)])


def _answers(text="Here is the answer."):
    return _Stream([_Chunk(content=text), _Chunk(finish_reason="stop")])


def _probe():
    return _Stream([_Chunk(tool_calls=[_TC(0, id="c1", name="probe")]),
                    _Chunk(tool_calls=[_TC(0, arguments="{}")], finish_reason="tool_calls")])


async def _run(monkeypatch, tmp_path, streams, **settings):
    monkeypatch.setattr(paths, "CONVO_DIR", tmp_path)
    app = _app()
    app.settings = Settings(tools_enabled=True, tool_iterations=10, autocompact_enabled=False,
                            wake_after_compact=False, clear_screen_after_compact=False, **settings)
    app.tools_enabled = True
    app.model_id = "fixture"
    app.available_models = ["fixture"]
    said = []
    app._system = lambda msg, *a, **k: said.append(str(msg))

    async def ready():
        pass
    app._ensure_chat_ready = ready
    app.plugins.add_tool(
        "test", {"type": "function", "function": {"name": "probe", "description": "t",
                                                  "parameters": {"type": "object", "properties": {}}}},
        lambda args: "ran", policy=SHELL_POLICY)
    rounds = iter(streams)
    requests = []

    async def create(**kw):
        if kw.get("purpose", "turn") != "turn":
            raise AssertionError(f"unexpected side call {kw.get('purpose')}")
        requests.append([dict(m) for m in kw.get("messages", [])])
        return next(rounds)

    monkeypatch.setattr(app_mod.model_transport, "for_app", lambda _a: SimpleNamespace(create=create))
    async with app.run_test(size=(100, 40)) as pilot:
        app._append({"role": "user", "content": "go"})
        app._stream()
        for _ in range(300):
            await pilot.pause()
            if not app._chat_running():
                break
    nudges = [m for m in app.conversation if m.get("role") == "user"
              and m.get("content") in (app_mod.AUTO_CONTINUE_STOPPED, app_mod.AUTO_CONTINUE_LENGTH)]
    return app, said, requests, nudges


@pytest.mark.asyncio
async def test_a_thinking_only_stop_is_continued_and_the_answer_lands(monkeypatch, tmp_path):
    app, said, requests, nudges = await _run(monkeypatch, tmp_path, [_thinks(), _answers()])
    assert len(requests) == 2, "one continue, then the answer"
    assert [m["content"] for m in nudges] == [app_mod.AUTO_CONTINUE_STOPPED]
    assert requests[1][-1]["content"] == app_mod.AUTO_CONTINUE_STOPPED, "the continue is what the model reads next"
    assert any(s.startswith("auto-continue (1/2): the model stopped after thinking") for s in said), said
    assert app.conversation[-1]["role"] == "assistant"
    assert app.conversation[-1]["content"] == "Here is the answer."


@pytest.mark.asyncio
async def test_it_stops_after_two_in_a_row(monkeypatch, tmp_path):
    app, said, requests, nudges = await _run(monkeypatch, tmp_path, [_thinks(), _thinks(), _thinks(), _answers()])
    assert len(requests) == 3, "two continues, then the turn ends as before (no loop)"
    assert len(nudges) == 2
    assert [s.split(":")[0] for s in said if s.startswith("auto-continue")] == ["auto-continue (1/2)",
                                                                              "auto-continue (2/2)"]


@pytest.mark.asyncio
async def test_a_thinking_stop_at_the_output_limit_says_so(monkeypatch, tmp_path):
    app, said, requests, nudges = await _run(monkeypatch, tmp_path, [_thinks(finish="length"), _answers()])
    assert [m["content"] for m in nudges] == [app_mod.AUTO_CONTINUE_LENGTH]
    assert any("hit the output limit while thinking" in s for s in said), said


@pytest.mark.asyncio
async def test_the_count_starts_again_after_a_real_round(monkeypatch, tmp_path):
    streams = [_thinks(), _thinks(), _probe(), _thinks(), _thinks(), _answers()]
    app, said, requests, nudges = await _run(monkeypatch, tmp_path, streams)
    assert len(requests) == 6 and len(nudges) == 4
    assert [s.split(":")[0] for s in said if s.startswith("auto-continue")] == [
        "auto-continue (1/2)", "auto-continue (2/2)", "auto-continue (1/2)", "auto-continue (2/2)"]


@pytest.mark.asyncio
async def test_the_setting_turns_it_off(monkeypatch, tmp_path):
    app, said, requests, nudges = await _run(monkeypatch, tmp_path, [_thinks(), _answers()],
                                             auto_continue_after_thinking=False)
    assert len(requests) == 1 and nudges == []
    assert not any(s.startswith("auto-continue") for s in said)


def test_the_setting_is_on_by_default():
    assert Settings().auto_continue_after_thinking is True
