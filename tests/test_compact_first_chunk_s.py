"""Compaction: first chunk time means the first chunk with content, not an
empty/role/keepalive chunk. Ryan 2026-12-14 found the card printing 'first
chunk 0.01s' for slices whose real TTFT the Basalt server logged as 6.8 s and
3.2 s (server lines s4 pp=22135 ttft=6.8s, s1 pp=6681 ttft=3.2s).

The stream here sends an empty delta first (arrival ~0), then sleeps before
the real content chunk. Before the fix app.py stamps first_chunk_s on the empty
chunk (~0.00); after the fix it stamps only on the content chunk (~0.60).
"""
from __future__ import annotations

import asyncio

from test_compaction_ui import _Chunk, _seed, _settle
from test_owner_compact import _bypass_owned_seat, _run
from test_compact_chunk_round_timing import _app

from litetui import app as app_mod


class _ArrivalStream:
    """A stream that arrives twice: an empty first chunk immediately, the
    content chunk after a deliberate delay."""
    def __init__(self, content):
        self._seq = [(0.0, ""), (0.60, content)]

    def __aiter__(self):
        self._it = iter(self._seq)
        return self

    async def __anext__(self):
        try:
            delay, text = next(self._it)
        except StopIteration:
            raise StopAsyncIteration
        if delay:
            await asyncio.sleep(delay)
        return _Chunk(content=text)


def _drive(app, monkeypatch):
    """Run a chunked compaction against a stream whose first chunk is empty."""

    async def create(**kw):
        text = kw["messages"][-1]["content"]
        content = ("slice text" if text.startswith(app_mod.SLICE_PROMPT)
                   else "FINAL SUMMARY")
        return _ArrivalStream(content)

    app.client.chat.completions.create = create

    timings: list = []
    orig_record = app_mod.CompactionCard.record_round

    def spy(self, timing):
        timings.append(dict(timing))
        return orig_record(self, timing)

    monkeypatch.setattr(app_mod.CompactionCard, "record_round", spy)

    async def body():
        async with app.run_test(size=(120, 40)) as pilot:
            _seed(app)
            app._compact()
            await _settle(app, pilot, ticks=20)

    _run(body())
    return timings


def test_first_chunk_s_is_the_first_content_chunk_not_an_empty_chunk(
    tmp_path, monkeypatch
):
    _bypass_owned_seat(monkeypatch)
    app = _app(tmp_path)
    app.settings.compact_chunk_tokens = 1
    timings = _drive(app, monkeypatch)
    assert timings, "the compaction never recorded a round"
    assert any(t.get("slice") for t in timings), "chunk mode did not run"
    for timing in timings:
        first = timing["first_chunk_s"]
        assert first is not None, f"a round recorded no first chunk: {timing}"
        assert first >= 0.50, (
            f"{timing['round']}: first_chunk_s stamped an empty chunk "
            f"({first:.2f}s) instead of the content chunk (~0.60s)"
        )
