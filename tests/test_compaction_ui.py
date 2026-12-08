"""Glass-box compaction: the act renders, live, in the house grammar.

Everywhere else compaction is a spinner and a prayer. These tests pin the
whole visible contract: the card with its plan line, the exact prompt in a
collapsed fold, the summary STREAMING into the body, the model's store
writes as real tool cards, the ledger, and failure written on the card
rather than swallowed. The fakes speak the streaming chunk protocol —
_compact streams now, and that is the feature.
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

import pytest

from _owned_seat import owned_app
from litetui import tool_approval

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from litetui import app as app_mod
from litetui.settings import Settings

# conftest supplies a per-test temporary conversation root and cleans it up.


# ── streaming fakes ────────────────────────────────────────────────────────

class _Fn:
    def __init__(self, name=None, arguments=None):
        self.name = name
        self.arguments = arguments


class _TC:
    def __init__(self, index=0, id=None, name=None, arguments=None):
        self.index = index
        self.id = id
        self.function = _Fn(name, arguments)


class _Delta:
    def __init__(self, content=None, reasoning=None, tool_calls=None):
        self.content = content
        self.reasoning_content = reasoning
        self.reasoning = None
        self.tool_calls = tool_calls


class _Chunk:
    def __init__(self, **kw):
        self.choices = [type("C", (), {"delta": _Delta(**kw)})()]
        self.usage = None


class _Stream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        self._it = iter(self._chunks)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration

    async def close(self):
        pass


def _scripted_create(rounds):
    """Each call to create() serves the next round's chunk list."""
    calls = []

    async def create(**kw):
        calls.append(kw)
        return _Stream(rounds[min(len(calls) - 1, len(rounds) - 1)])

    return create, calls


def off_local_lm_studio(a):
    """Keep legacy compaction fixtures on the custom backend they model.

    The custom server is not request-JIT or VRAM-gated. Rebind the client as
    the app's factory does so for_app's stale-pair guard remains satisfied.
    """
    from litetui import model_transport
    from litetui.custom_backend import CustomBackend

    a.backend = CustomBackend(a.settings)
    a._client_binding = model_transport.bind_client(a.client, a.backend)
    return a


def _app(make_app=owned_app, **overrides):
    a = make_app(initial_backend="custom", initial_model="fixture")
    a.model_id = a._agent_session.authority.model
    a.seat.registered = True  # external registration acknowledged
    base = dict(clear_screen_after_compact=False, compact_keep_recent=2,
                wake_after_compact=False)
    base.update(overrides)
    for name, value in base.items():
        setattr(a.settings, name, value)
    a._connect = lambda: None
    a._fetch_ctx_window = lambda: None
    off_local_lm_studio(a)
    a.backend._get = lambda path: {"data": [{"id": a.model_id}]}
    return a


def _seed(a):
    a.conversation = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "the ancient history"},
        {"role": "assistant", "content": "long reply about it"},
        {"role": "user", "content": "recent question"},
        {"role": "assistant", "content": "recent answer"},
    ]


async def _settle(a, pilot, ticks=8):
    for _ in range(ticks):
        await pilot.pause()
        await asyncio.sleep(0)


def _run(coro):
    return asyncio.run(coro)


def _card(a):
    cards = a.screen.query(app_mod.CompactionCard)
    assert cards, "no CompactionCard mounted — the glass box never appeared"
    return cards.last()


# ── the card ───────────────────────────────────────────────────────────────

def test_compaction_mounts_a_card_with_the_plan(make_app):
    async def body():
        create, _ = _scripted_create([[_Chunk(content="a summary")]])
        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)

            card = _card(a)
            plan = str(card._plan.render())
            assert "keeping the last 2" in plan
            assert "messages" in plan
    _run(body())


def test_the_exact_prompt_is_present_and_folded(make_app):
    """The prompt users were never allowed to see — present, but folded:
    its default view is the fold line, not a wall of instructions."""
    async def body():
        create, _ = _scripted_create([[_Chunk(content="s")]])
        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)

            fold = _card(a).prompt_fold
            assert isinstance(fold, app_mod.FoldBlock)
            assert not fold.expanded, "the prompt should start folded"
            held = str(fold.scroll.query_one(app_mod.Static).render())
            head = app_mod.COMPACT_PROMPT.strip()[:40]
            assert head in held, "the fold must hold the EXACT prompt sent"

            fold.set_expanded(True)
            assert fold.expanded
    _run(body())


def test_the_summary_streams_into_the_card_and_finalises_as_markdown(make_app):
    async def body():
        create, _ = _scripted_create([
            [_Chunk(content="part one, "), _Chunk(content="part two")]
        ])
        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)

            card = _card(a)
            assert "part one, part two" in str(card.body.render())
            # and the conversation was actually rebuilt around it
            assert any("part one, part two" in str(m.get("content", ""))
                       for m in a.conversation)
            status = str(card.status.render())
            assert "done" in status and "→" in status, status
    _run(body())


def test_model_thinking_during_compaction_is_shown_in_a_thinking_block(make_app):
    async def body():
        create, _ = _scripted_create([
            [_Chunk(reasoning="weighing what to keep"), _Chunk(content="s")]
        ])
        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)

            card = _card(a)
            assert card.thinking is not None, "reasoning arrived and no block"
            assert "weighing what to keep" in card.thinking._buffer
    _run(body())


def test_store_writes_render_as_tool_cards_and_reach_the_ledger(tmp_path, monkeypatch, make_app):
    """The most interesting part of a compaction is the model deciding what
    is durable and writing it to the store — previously invisible."""
    async def body():
        rounds = [
            # round 1: the model calls write (streamed as deltas)
            [
                _Chunk(tool_calls=[_TC(0, id="c1", name="write")]),
                _Chunk(tool_calls=[_TC(0, arguments='{"path": "memory.md", ')]),
                _Chunk(tool_calls=[_TC(0, arguments='"content": "durable"}')]),
            ],
            # round 2: the summary
            [_Chunk(content="the distilled summary")],
        ]
        create, calls = _scripted_create(rounds)
        a = _app(make_app)
        records = []
        monkeypatch.setattr(a.store, "write_record", records.append)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a.tools_enabled = True
            written = {}
            a._dispatch_for = lambda name: (
                (lambda args: written.update(args) or "ok") if name == "write" else None
            )
            # Tool policy now requires a real host decision before compaction
            # may write durable memory. This test is about the visible tool
            # card/ledger path, so approve that independent boundary once.
            async def approve(_screen):
                return tool_approval.ONCE
            a.push_screen_wait = approve
            a._compact()
            await _settle(a, pilot, ticks=12)

            card = _card(a)
            tools = card.query(app_mod.ToolMessage)
            assert tools, "the write never rendered as a tool card"
            tool = tools.first()
            assert tool.tool_name == "write"
            assert tool._result == "ok"
            # The write tool resolves a relative path against the workspace before it runs.
            assert Path(written.get("path", "")).name == "memory.md", "the tool never ran"

            status = str(card.status.render())
            assert "persisted" in status and "memory.md" in status, status

            # the second round's request carried the tool result back
            metrics = next(r for r in records if r["type"] == "truncate")["measurements"]
            assert metrics["store_files"] == ["memory.md"]
            assert metrics["auto"] is False
            assert len(metrics["rounds"]) == 2
            assert metrics["rounds"][0]["tools_s"] > 0
            assert len(card.query(".compaction-round")) == 2
            assert all(row.size.height > 0 for row in card.query(".compaction-round"))
            assert calls[0]["stream_options"] == {"include_usage": True}
            assert len(calls) == 2
            roles = [m.get("role") for m in calls[1]["messages"]]
            assert "tool" in roles
    _run(body())


def test_failure_is_written_on_the_card_not_swallowed(make_app):
    async def body():
        async def boom(**kw):
            raise RuntimeError("server fell over")

        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            before = list(a.conversation)
            a.client.chat.completions.create = boom
            a._compact()
            await _settle(a, pilot)

            card = _card(a)
            assert card.has_class("failed")
            status = str(card.status.render())
            assert "failed" in status and "unchanged" in status
            assert a.conversation == before, "a failed compact must change nothing"
    _run(body())


def test_no_summary_after_all_rounds_fails_the_card(make_app):
    async def body():
        create, _ = _scripted_create([[_Chunk(content="")]])
        a = _app(make_app, compact_max_tool_iters=1)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)

            assert _card(a).has_class("failed")
    _run(body())


def test_autocompact_marks_the_card_automatic(make_app):
    async def body():
        create, _ = _scripted_create([[_Chunk(content="s")]])
        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact_is_auto = True          # what _maybe_autocompact sets
            a._handle_command("/compact")
            await _settle(a, pilot)

            card = _card(a)
            assert card.auto
            assert "automatic" in str(card._title.render())
            assert a._compact_is_auto is False, "the flag must be consumed"
    _run(body())


def test_a_manual_compact_after_an_aborted_auto_is_not_marked_auto(make_app):
    """The flag is read-and-cleared at the METHOD HEAD: an autocompact that
    aborts early (nothing to compact) must not leak its flag onto the next
    manual compact."""
    async def body():
        create, _ = _scripted_create([[_Chunk(content="s")]])
        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            a.conversation = [{"role": "user", "content": "hi"}]   # too short
            a.client.chat.completions.create = create
            a._compact_is_auto = True
            a._handle_command("/compact")      # aborts: nothing to compact
            await _settle(a, pilot)

            _seed(a)
            a._handle_command("/compact")      # manual
            await _settle(a, pilot)

            assert _card(a).auto is False, "the auto flag leaked across compacts"
    _run(body())


def test_the_request_actually_streams(make_app):
    """The whole feature rests on stream=True — a silent revert to blocking
    calls would keep the card but kill the glass."""
    async def body():
        create, calls = _scripted_create([[_Chunk(content="s")]])
        a = _app(make_app)
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)
            assert calls and calls[0].get("stream") is True
    _run(body())


def test_a_local_lm_studio_compaction_is_refused_and_changes_nothing(make_app):
    """Explicit WS3 admission still refuses LM Studio JIT before any request."""
    async def body():
        create, calls = _scripted_create([[_Chunk(content="s")]])
        a = make_app(initial_model="fixture")
        a.model_id = a._agent_session.authority.model
        a.seat.registered = True  # external registration acknowledged
        a.settings = Settings(clear_screen_after_compact=False, compact_keep_recent=2,
                              wake_after_compact=False)
        a._connect = lambda: None
        a._fetch_ctx_window = lambda: None
        said = []
        a._system = lambda msg, *x, **k: said.append(str(msg))
        from litetui.llm_backend import LMStudioBackend
        assert isinstance(a.backend, LMStudioBackend), "premise: the app boots on LM Studio"
        a.backend._native_models = lambda: [{"id": a.model_id}]
        a.backend.resource_admission = object()  # explicit unfinished WS3 admission
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            before = list(a.conversation)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)
            assert calls == [], "no request may leave for a local LM Studio"
            assert a.conversation == before
            assert any("BLOCKED" in s and "LM Studio" in s for s in said), said
    _run(body())


# ── the signed delta: one formatter, every channel (T1460 follow-up) ────────

def test_the_compaction_delta_is_signed_in_one_place():
    """THE one formatter for every compaction channel. A toy conversation can
    GROW under compaction (summary + kept pairs outweigh a tiny history); a
    hardcoded minus then prints a double minus and lies about the direction
    -- the T1460 merge commit called the artifact out ("- -5%")."""
    shrink = app_mod._compaction_delta(5)
    grow = app_mod._compaction_delta(-5)
    assert shrink == "\u22125%"
    assert grow == "+5%"
    for pct in (0, 5, -5, 189, -189):
        tok = app_mod._compaction_delta(pct)
        assert "- -" not in tok and "--" not in tok and "\u2212-" not in tok
        assert tok[0] in "\u2212+"


def test_a_growing_compaction_reports_growth_and_never_a_double_minus(make_app):
    """The visible system line, end to end: the fake summary is deliberately
    LONGER than the seeded history, so the conversation grows and pct goes
    negative -- the exact case the hardcoded minus printed wrong."""
    async def body():
        long_summary = "summary " * 80  # longer than the whole seeded history
        create, _ = _scripted_create([[_Chunk(content=long_summary)]])
        a = _app(make_app)
        said = []
        a._system = lambda msg, *x, **k: said.append(str(msg))
        async with a.run_test(size=(120, 40)) as pilot:
            _seed(a)
            a.client.chat.completions.create = create
            a._compact()
            await _settle(a, pilot)
        lines = [s for s in said if "Compacted:" in s]
        assert lines, f"the compaction never reported; said={said}"
        line = lines[0]
        assert "- -" not in line and "--" not in line and "\u2212-" not in line, line
        m = re.search(r"([\d,]+) \u2192 ([\d,]+) chars, (\S+?)\)", line)
        assert m, line
        before, after = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
        tok = m.group(3)
        assert after > before, "premise: the fake summary must grow the history"
        assert tok.startswith("+"), f"growth must read as +, got {tok!r}"
    _run(body())
