"""T1476: the meter counts what came in since the last usage frame, and a full window still compacts.

Seen 2026-12-17 on a 131,072-token window. The last reply's usage frame said 99,629 tokens. The seat then
read several files, about 29,000 tokens, and the compaction announced "context at 76%" because only the
frame was counted. Its request was refused: 128,503 tokens of prompt plus 36,288 asked. The server named
2,561 tokens of room, the summary was asked for in that, and the next round (132,572) was over the window:
"Compact failed - conversation unchanged".
"""
import copy
from types import SimpleNamespace as NS

import pytest
from test_card_summary import _TC, _Chunk, _probe, _Stream
from test_ninfer_prefix_cache import CHAT_TOOLS, _on
from test_pause import _agentic_app
from test_wake_after_compact import _app, _seed, _settle

from litetui import app as app_mod
from litetui import model_transport

WINDOW = 131_072
FRAME = 99_629


# ── the meter and the trigger are one number ─────────────────────────────────────────────────────────

def _frame(total):
    chunk = _Chunk(content=None)
    chunk.choices = []
    chunk.usage = NS(prompt_tokens=total - 100, completion_tokens=100, total_tokens=total)
    return chunk


async def _turn_with_a_tool_result(monkeypatch, tmp_path, result, *, frame=FRAME, reads=1):
    """One request whose frame says `frame`, `reads` tool results of `result`, and whatever the app does next."""
    app = _agentic_app(monkeypatch, tmp_path, on_tool=lambda: result)
    app.settings.autocompact_enabled = True
    app.settings.compact_keep_recent = 0
    app.settings.tool_context_mode = "verbatim"
    app._kick_card_summary = lambda *args: None
    app._fetch_ctx_window = lambda: None
    app.calls, app.meter, app.commands = [], [], []
    app._handle_command = app.commands.append

    async def ready(**kwargs):
        pass

    app._ensure_chat_ready = ready

    async def create(**kwargs):
        app.calls.append(kwargs.get("purpose", "turn"))
        app.meter.append((app.ctx_used, app.ctx_label_text.plain))
        if len(app.calls) == 1:
            asks = [_Chunk(tool_calls=[_TC(i, id=f"c{i}", name="probe", arguments="{}")]) for i in range(reads)]
            return _Stream([_Chunk(content="reading"), *asks, _frame(frame)])
        return _Stream([_Chunk(content="finished")])

    monkeypatch.setattr(app_mod.model_transport, "for_app", lambda _: NS(create=create))
    async with app.run_test(size=(140, 40)) as pilot:
        app.ctx_max, app.ctx_loaded = WINDOW, True
        app._append({"role": "user", "content": "read the files"})
        app._stream()
        for _ in range(160):
            await pilot.pause(.05)
            if (app.commands or len(app.calls) >= 2) and not app._chat_running():
                break
        app.final_label = app.ctx_label_text.plain
    return app


@pytest.mark.asyncio
async def test_the_incident_is_announced_at_the_size_that_triggered_it(monkeypatch, tmp_path):
    app = await _turn_with_a_tool_result(monkeypatch, tmp_path, "x" * 29_000, reads=3)
    assert app.calls == ["turn"] and app.commands == ["/compact"], (app.calls, app.said)
    said = next(s for s in app.said if s.startswith("Auto-compacting"))
    pct = round(100 * app.ctx_used / WINDOW)
    assert 96 <= pct <= 100, f"99,629 plus about 29,000 is 98% of the window, not {pct}%"
    assert "context at 76%" not in said and f"context at {app.ctx_used * 100 // WINDOW}%" in said, said
    assert f"{app.ctx_used:,}" in app.final_label, "the footer shows the number the trigger used"


@pytest.mark.asyncio
async def test_the_meter_moves_before_the_next_request_goes_out(monkeypatch, tmp_path):
    app = await _turn_with_a_tool_result(monkeypatch, tmp_path, "x" * 9_000, frame=50_000)
    assert app.calls == ["turn", "turn"] and not app.commands
    used, label = app.meter[1]
    assert used == 53_000 and "53,000" in label, (used, label)


@pytest.mark.asyncio
async def test_typed_text_counts_and_the_next_frame_replaces_the_estimate(monkeypatch, tmp_path):
    app = await _turn_with_a_tool_result(monkeypatch, tmp_path, "ok", frame=50_000)
    app._guard_base = (app.convo_id, len(app.conversation), 60_000, app.conversation[-1])
    app._note_frame(60_000)
    assert app._ctx_exact()
    app._append({"role": "user", "content": "y" * 3_000})
    assert app.ctx_used == 61_000 and not app._ctx_exact()
    app._note_frame(62_345)
    assert app.ctx_used == 62_345 and app._ctx_exact()


@pytest.mark.asyncio
async def test_CONTROL_without_a_frame_the_meter_is_left_alone(monkeypatch, tmp_path):
    """Nothing to add to: a guess for the whole conversation is not shown as a reading."""
    app = await _turn_with_a_tool_result(monkeypatch, tmp_path, "ok", frame=50_000)
    app._guard_base, app.ctx_used = None, None
    app._append({"role": "user", "content": "y" * 3_000})
    assert app.ctx_used is None


@pytest.mark.asyncio
async def test_a_native_backends_own_number_is_a_reading_not_our_estimate(monkeypatch, tmp_path):
    app = await _turn_with_a_tool_result(monkeypatch, tmp_path, "ok", frame=50_000)
    app._guard_base = (app.convo_id, len(app.conversation), 60_000, app.conversation[-1])
    app._append({"role": "user", "content": "y" * 3_000})
    assert not app._ctx_exact()
    app.backend.owns_native_turns = True
    app.ctx_used = 70_000                                       # the native loop writes it directly
    app._append({"role": "user", "content": "y" * 3_000})
    assert app.ctx_used == 70_000 and app._ctx_exact(), "the native loop counts its own context"


# ── a compaction that does not fit drops the tail it keeps verbatim anyway ───────────────────────────

def _server(monkeypatch, *, full_prompt, head_prompt, newest, tool_rounds=0, window=WINDOW):
    """Refuses as Basalt does: prompt + max_tokens over the window, with the room it has in the words."""
    log = []

    async def create(purpose=None, **kw):
        if purpose != "compaction":
            return _Stream([_Chunk(content="ok")])
        sends_tail = newest in kw["messages"]
        prompt = (full_prompt if sends_tail else head_prompt) + 4_069 * sum(
            m.get("role") == "tool" and m.get("name") == "probe" for m in kw["messages"])
        fits = prompt + kw["max_tokens"] + 8 <= window
        log.append(NS(tail=sends_tail, asked=kw["max_tokens"], fits=fits, messages=copy.deepcopy(kw["messages"])))
        if not fits:
            raise RuntimeError(
                f"Error code: 400 - request exceeds the context window: prompt ({prompt} tokens) + max tokens "
                f"({kw['max_tokens']}) exceeds the context ({window}); requests are never truncated. Send a "
                f"smaller max_tokens (at most {max(0, window - 8 - prompt)} here)")
        answered = sum(e.fits for e in log)
        return _Stream(_probe(answered) if answered <= tool_rounds else [_Chunk(content="the summary body")])

    monkeypatch.setattr(model_transport, "for_app", lambda app: NS(create=create))
    return log


def _full_window_app(monkeypatch, **kw):
    monkeypatch.setattr(app_mod.LiteTUI, "_validate_owned_execution", lambda self, **k: None)
    a = _on(_app(compact_keep_recent=2, compact_max_tokens=24_000), "basalt")
    _seed(a)
    a._last_chat_tools = CHAT_TOOLS
    a.ctx_max, a.ctx_loaded, a.ctx_used = WINDOW, True, 128_000
    a.notes = []
    a._system = lambda text, *x, **k: a.notes.append(text)

    async def execute(name, args, **k):
        return "tool output", True

    a._execute_tool = execute
    return a


async def _compact(a):
    async with a.run_test() as pilot:
        a._compact()
        await _settle(a, pilot)


def _landed(a):
    return any("the summary body" in str(m.get("content", "")) for m in a.conversation)


@pytest.mark.asyncio
async def test_the_incident_compacts_by_leaving_the_recent_messages_out(monkeypatch):
    a = _full_window_app(monkeypatch)
    log = _server(monkeypatch, full_prompt=128_503, head_prompt=99_500, newest=a._request_messages()[-1],
                  tool_rounds=1)
    await _compact(a)
    assert _landed(a), a.notes
    assert not any("Compact failed" in n for n in a.notes), a.notes
    assert [e.tail for e in log if e.fits] == [False, False], "no summary is squeezed into 2,561 tokens"
    assert all(e.asked >= 24_000 for e in log if e.fits), "the room asked for is the configured one or the server's"


@pytest.mark.asyncio
async def test_room_that_runs_out_in_a_later_round_keeps_what_step_one_did(monkeypatch):
    a = _full_window_app(monkeypatch)
    log = _server(monkeypatch, full_prompt=122_000, head_prompt=93_000, newest=a._request_messages()[-1],
                  tool_rounds=1)
    await _compact(a)
    assert _landed(a), a.notes
    done = [e for e in log if e.fits]
    assert done[0].tail and not done[-1].tail, "the first round fitted with the tail, the second did not"
    assert any(m.get("role") == "tool" for m in done[-1].messages), "the first round's tool result went missing"
    assert done[-1].asked >= 24_000, "9,064 was the longer request's room, not this one's"


@pytest.mark.asyncio
async def test_the_shorter_request_is_sized_by_the_servers_own_number_too(monkeypatch):
    a = _full_window_app(monkeypatch)
    log = _server(monkeypatch, full_prompt=128_503, head_prompt=115_000, newest=a._request_messages()[-1])
    await _compact(a)
    assert _landed(a), a.notes
    assert log[-1].fits and not log[-1].tail and log[-1].asked == WINDOW - 8 - 115_000


@pytest.mark.asyncio
async def test_CONTROL_a_workable_number_is_believed_with_the_tail_still_sent(monkeypatch):
    a = _full_window_app(monkeypatch)
    log = _server(monkeypatch, full_prompt=110_000, head_prompt=80_000, newest=a._request_messages()[-1])
    await _compact(a)
    assert _landed(a), a.notes
    assert log[-1].tail and log[-1].asked == WINDOW - 8 - 110_000


@pytest.mark.asyncio
async def test_CONTROL_a_server_that_accepts_is_never_second_guessed(monkeypatch):
    """No estimate touches the summary budget: T0696 did, threw away a compaction that fitted, and was reverted."""
    a = _full_window_app(monkeypatch)
    log = _server(monkeypatch, full_prompt=10, head_prompt=10, newest=a._request_messages()[-1])
    a.ctx_used = 131_000
    await _compact(a)
    assert _landed(a) and len(log) == 1 and log[0].tail and log[0].asked >= 24_000
