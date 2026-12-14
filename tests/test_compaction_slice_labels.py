"""Compaction card labels: slice requests are slices, not rounds. Ryan 2026-12-14
found 'Round 1, Round 2' twice because app.py records each slice with round=si
and widgets.py prints every timing as 'Round N'. The follow-up merge rounds
also start at 1, so the card shows the same round numbers again.

Assert the rendered row labels match the timings: slice timings say 'Slice i/N',
later merge timings say 'Round n'.
"""
from __future__ import annotations

from test_compaction_ui import _Chunk, _Stream, _seed, _settle
from test_owner_compact import _bypass_owned_seat, _run
from test_compact_first_chunk_s import _app

from litetui import app as app_mod


def _drive_labels(app, monkeypatch):
    """Run a chunked compaction and capture each record_round row label."""

    async def create(**kw):
        text = kw["messages"][-1]["content"]
        content = ("slice text" if text.startswith(app_mod.SLICE_PROMPT)
                   else "FINAL SUMMARY")
        return _Stream([_Chunk(content=content)])

    app.client.chat.completions.create = create

    timings: list = []
    labels: list = []
    orig_record = app_mod.CompactionCard.record_round

    def spy(self, timing):
        timings.append(dict(timing))
        orig_record(self, timing)
        rows = [
            r for r in self.query(app_mod.Static)
            if r.has_class("compaction-round")
        ]
        labels.append(str(rows[-1].render()).split(":", 1)[0].strip())
        return None

    monkeypatch.setattr(app_mod.CompactionCard, "record_round", spy)

    async def body():
        async with app.run_test(size=(120, 40)) as pilot:
            _seed(app)
            app._compact()
            await _settle(app, pilot, ticks=20)
        return timings, labels

    return _run(body())


def test_slice_rows_are_labelled_slices_not_rounds(tmp_path, monkeypatch):
    _bypass_owned_seat(monkeypatch)
    app = _app(tmp_path)
    app.settings.compact_chunk_tokens = 1
    timings, labels = _drive_labels(app, monkeypatch)
    assert any(t.get("slice") for t in timings), "chunk mode did not run"
    expected = [
        f"Slice {t['slice']}/{t['of']}" if t.get("slice") else f"Round {t['round']}"
        for t in timings
    ]
    assert labels == expected, (
        f"card labels do not match timings: {labels} != {expected}"
    )
    assert labels.count("Round 1") == expected.count("Round 1"), (
        "a slice row was printed as Round 1"
    )
