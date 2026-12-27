"""A reply stuck repeating itself is stopped, dropped and asked for once more; nothing else is touched."""
import random

import pytest
import test_auto_continue_after_thinking as harness
from test_auto_continue_after_thinking import _TC, _Chunk, _Stream

from litetui import litebench_mode, repeat_guard
from litetui.settings import Settings

LOOP = "Emit.\n\nOkay, writing the file now.\n\nEmit the tool call.\n\n"


def pieces(text, size=5):
    return [text[i:i + size] for i in range(0, len(text), size)]


def stuck_at(text, where="answer"):
    """Characters streamed when the guard calls it a loop, or None."""
    guard = repeat_guard.RepeatGuard()
    for n, piece in enumerate(pieces(text), 1):
        if guard.stuck(where, piece):
            return n * 5
    return None


def prose(chars):
    rng = random.Random(7)
    words = ["the", "parser", "reads", "each", "line", "and", "keeps", "a", "table", "of", "names", "while", "file", "port"]
    return " ".join(rng.choice(words) for _ in range(chars // 5))[:chars]


# ── the measure ───────────────────────────────────────────────────────────────────────────────

def test_a_loop_is_seen_after_one_window_wherever_it_starts():
    assert stuck_at(LOOP * 200) == repeat_guard.WINDOW
    before = prose(6000)
    at = stuck_at(before + LOOP * 200)
    assert len(before) < at <= len(before) + repeat_guard.WINDOW + 1000


def test_healthy_repetition_is_left_alone():
    table = "".join(f"| row {i} | {i * 37 % 101} | ok |\n" for i in range(600))
    code = "".join(f"    assert parse('{i}') == {i}\n" for i in range(400))
    for text in (prose(30_000), table, code, LOOP * 40):  # the last one is short of a window
        assert stuck_at(text) is None


def test_thinking_and_answer_are_two_texts():
    guard = repeat_guard.RepeatGuard()
    half = LOOP * (repeat_guard.WINDOW // len(LOOP) // 2 + 5)
    assert not any(guard.stuck("thinking", p) for p in pieces(half))
    assert not any(guard.stuck("answer", p) for p in pieces(half))


# ── through the real loop ─────────────────────────────────────────────────────────────────────

def loops(kind="reasoning_content", chars=12_000):
    return _Stream([_Chunk(**{kind: p}) for p in pieces((LOOP * 300)[:chars], 1000)] + [_Chunk(finish_reason="length")])


def answers(text="Here is the answer."):
    return _Stream([_Chunk(content=text), _Chunk(finish_reason="stop")])


async def run(monkeypatch, tmp_path, streams, local=True, **settings):
    make = harness._app

    def app_on():
        app = make()
        monkeypatch.setattr(repeat_guard, "BACKENDS", {app.backend.name} if local else set())
        return app
    monkeypatch.setattr(harness, "_app", app_on)
    app, said, requests, _ = await harness._run(monkeypatch, tmp_path, streams, **settings)
    return app, said, requests


def retries(app):
    return [m for m in app.conversation if m.get("content") == repeat_guard.RETRY]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["reasoning_content", "content"])
async def test_the_loop_is_stopped_dropped_and_asked_once_more(monkeypatch, tmp_path, kind):
    stream, closed = loops(kind), []
    close = stream.close

    async def note_close():
        closed.append(sum(1 for _ in stream._it))  # what the engine never had to write
        await close()
    stream.close = note_close
    app, said, requests = await run(monkeypatch, tmp_path, [stream, answers()])
    assert len(requests) == 2
    assert closed[0] == 9, "12 pieces and an end were coming; it stopped after the first window, 4 pieces"
    assert requests[1][-1] == {"role": "user", "content": repeat_guard.RETRY}
    assert [m["role"] for m in app.conversation if m["role"] != "system"] == ["user", "user", "assistant"]
    assert app.conversation[-1]["content"] == "Here is the answer."
    assert "Emit" not in str(app.conversation[1:])
    assert sum("stuck repeating" in s for s in said) == 1


@pytest.mark.asyncio
async def test_a_second_loop_in_a_row_runs_on_as_before(monkeypatch, tmp_path):
    app, _, requests = await run(monkeypatch, tmp_path, [loops("content"), loops("content"), answers()])
    assert len(requests) == 2 and len(retries(app)) == 1
    assert len(app.conversation[-1]["content"]) == 12_000


@pytest.mark.asyncio
async def test_switched_off_the_reply_runs_to_its_end(monkeypatch, tmp_path):
    app, _, requests = await run(monkeypatch, tmp_path, [loops("content"), answers()],
                                 retry_repeating_reply=False)
    assert len(requests) == 1 and not retries(app)
    assert len(app.conversation[-1]["content"]) == 12_000


@pytest.mark.asyncio
async def test_a_tool_call_with_repetitive_arguments_is_never_cut(monkeypatch, tmp_path):
    call = _Stream([_Chunk(tool_calls=[_TC(0, id="c1", name="probe")])]
                   + [_Chunk(tool_calls=[_TC(0, arguments=a)]) for a in ['{"text": "', *["0" * 1000] * 9, '"}']]
                   + [_Chunk(content=p) for p in pieces("0" * 6000, 1000)]
                   + [_Chunk(finish_reason="tool_calls")])
    app, _, _ = await run(monkeypatch, tmp_path, [call, answers()])
    assert not retries(app)
    assert any(m["role"] == "tool" for m in app.conversation)


@pytest.mark.asyncio
async def test_a_backend_that_may_be_billed_is_not_asked_twice(monkeypatch, tmp_path):
    assert {"basalt", "strata", "ninfer", "llamacpp", "lmstudio"} <= repeat_guard.BACKENDS
    assert not {"custom", "codex", "claude", "anthropic"} & repeat_guard.BACKENDS
    app, _, requests = await run(monkeypatch, tmp_path, [loops("content"), answers()], local=False)
    assert len(requests) == 1 and not retries(app)


def test_on_by_default_and_off_in_a_benchmark():
    assert Settings().retry_repeating_reply is True
    assert litebench_mode.FORCED["retry_repeating_reply"] is False
