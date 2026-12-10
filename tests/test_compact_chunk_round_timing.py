"""Chunked compaction: every slice round reaches the card with the keys it reads.

Live failure 2026-12-09 (convo 4cb66c9e, 21:43): _compact_body's chunked slice
round built its timing dict without `first_chunk_s`/`tools_s`; CompactionCard
.record_round reads both unconditionally (widgets.py), so the first slice
killed the compaction with a KeyError that the failure handler then dressed up
as server speech — "The server said: 'first_chunk_s'" — sending the seat after
an engine that was never involved. These tests drive the REAL chunked path with
a scripted stream and pin: slice rounds record complete timings, the
compaction completes, and a local exception is never attributed to the server.

The app is built inline (owner_compact's shape, non-owner): pytest fixtures
are not callable, and owner=False needs no owner dir, so no fixture name is
re-registered or shadowed here.
"""
from __future__ import annotations

from test_compaction_ui import _Chunk, _seed, _settle, _Stream, off_local_lm_studio
from test_owner_compact import _bypass_owned_seat, _run

from litetui import app as app_mod
from litetui import settings as lt_settings
from litetui.agent_launch_context import ordinary
from litetui.settings import Settings


def _app(tmp_path):
    """A non-owner app on a plain local backend — the owner_compact builder's
    shape, inlined: fixtures are not callable, and owner=False needs no owner
    dir, so nothing here re-registers or shadows a fixture name."""
    session = ordinary(tmp_path, lt_settings.load())
    app = app_mod.LiteTUI(agent_session=session, owner_memory_dir=None)
    app._connect = lambda: None
    app._fetch_ctx_window = lambda: None
    app._apply_context_length = lambda: None
    app._materialise_convo()
    app.settings = Settings(clear_screen_after_compact=False, compact_keep_recent=2,
                            wake_after_compact=False)
    return off_local_lm_studio(app)


def _drive_chunked(app, monkeypatch, *, spy_raises=None):
    """Run a chunked compaction; return (timings seen by record_round, events, system msgs).

    The scripted stream keys off the prompt shape: slice rounds ask for
    SLICE_PROMPT, the merge rounds ask for the compact prompt — so the
    fixture is immune to however many slices the seeded head splits into.
    """
    calls = []

    async def create(**kw):
        calls.append(kw)
        text = kw["messages"][-1]["content"]
        if text.startswith(app_mod.SLICE_PROMPT):
            return _Stream([_Chunk(content="slice text")])
        return _Stream([_Chunk(content="FINAL SUMMARY")])

    events: list = []
    system: list = []
    original_truncate = app._truncate

    def truncate(*a, **k):
        events.append("truncate")
        return original_truncate(*a, **k)

    app._truncate = truncate
    app._system = lambda text, *a, **k: system.append(text)
    app.client.chat.completions.create = create

    timings: list = []
    orig_record = app_mod.CompactionCard.record_round

    def spy(self, timing):
        timings.append(dict(timing))
        if spy_raises is not None and timing.get("slice"):
            raise spy_raises
        return orig_record(self, timing)

    monkeypatch.setattr(app_mod.CompactionCard, "record_round", spy)

    async def body():
        async with app.run_test(size=(120, 40)) as pilot:
            _seed(app)
            app._compact()
            await _settle(app, pilot, ticks=20)

    _run(body())
    return timings, events, system


def test_chunked_compaction_records_every_slice_round_with_full_timing(tmp_path, monkeypatch):
    _bypass_owned_seat(monkeypatch)
    app = _app(tmp_path)
    app.settings.compact_chunk_tokens = 1  # force chunk mode on the seeded head
    timings, events, system = _drive_chunked(app, monkeypatch)
    slice_timings = [t for t in timings if t.get("slice")]
    assert len(slice_timings) >= 2, "the head never chunked — this test stopped testing the bug"
    for timing in timings:
        assert "first_chunk_s" in timing, f"a round reached the card without the key it reads: {timing}"
        assert "tools_s" in timing
    assert events == ["truncate"], "chunked compaction died before truncating"
    assert "FINAL SUMMARY" in app.conversation[1]["content"]
    assert not any("Compact failed" in m or "The server said" in m for m in system)


def test_a_local_keyerror_is_never_reported_as_speech_from_the_server(tmp_path, monkeypatch):
    _bypass_owned_seat(monkeypatch)
    app = _app(tmp_path)
    app.settings.compact_chunk_tokens = 1
    _timings, events, system = _drive_chunked(
        app, monkeypatch, spy_raises=KeyError("first_chunk_s"))
    assert not events, "a dead slice must not truncate"
    assert any("KeyError" in m for m in system)
    assert not any("The server said" in m for m in system), \
        "a local failure was dressed up as server speech again"