"""B2 proposals 1 and 2: a bound job must SAY what binding it carries, and
the bound drop must SPEAK once the owner is provably stale.

B2-1 — `schedule_self` always binds seat + conversation (T0495), which means
the job dies the moment that conversation stops running. The receipt named
the owner ids but never stated the CONSEQUENCE: "this job will only fire
while conversation X is running." The receipt now says so, and names the
durable alternative (`/cron add`, unscoped).

B2-2 — gate 1 (`self_target_matches`) drops a bound job on every non-owning
seat at a bare `return` BEFORE the lease: the scoped shape of B1's silent
gates. B1-2 healed the UNSCOPED loop shape at the loop guard; this is the
scoped shape. The note is deliberately NOT a pause: a bound job's owner
identity is not a loop's `next_run_at`, and pausing on a sibling's guess is
exactly what the guard's invariant forbids. One line per stale EPISODE per
seat, two-phase like the heal: the first stale sighting only records, the
line waits out `STALE_LOOP_GRACE`, so a machine that was off relaunching
cannot false-note a live owner (it fires within a tick). A row that stops
being stale clears the entry.

Staleness for the scoped shapes (scheduler.bound_job_stale_age):
  * loops answer from `next_run_at` — B1-2's policy, unchanged;
  * crons answer from `last_fired_slot` (or `created` if never fired), with
    the period measured AT that point: the bar is
    max(STALE_LOOP_FLOOR, 4 × period), so a daily job's bar is 4 days and a
    yearly job's is effectively never — a slow schedule or a weekend gap is
    never mistaken for death.
"""
# ruff: noqa: F811 - imported pytest fixture is injected into same-named arguments

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from test_approval_relay_t1049b import _ryans, disposable_presence, wire  # noqa: F401
from test_schedule_self_t0495 import ready, request

from litetui import app as app_mod
from litetui import scheduler


def _now():
    """The scheduler reads local wall time throughout; these tests match it."""
    return datetime.now()  # noqa: DTZ005 - scheduler local wall time


def _run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------
# B2-1 — the creation receipt states the binding consequence
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_schedule_self_receipt_states_the_binding_consequence(wire):
    """The ids alone do not say what binding MEANS. The receipt must state the
    consequence and the unscoped alternative. B2-3 (Ryan 2026-12-08: "Seat
    only") moved the scope from conversation to SEAT: the wording must name
    the seat and must NOT name the conversation as the bound scope."""
    app = _ryans(ready())
    result = await app.cron.schedule_self(request())
    note = result["binding"]
    assert app.seat.agent_id[:8] in note, f"the receipt does not name the seat: {note!r}"
    assert "BOUND" in note, f"the receipt does not say the job is bound: {note!r}"
    assert "seat" in note.lower(), f"the wording does not state the seat scope: {note!r}"
    assert app.convo_id[:8] not in note, (
        f"the conversation is not the bound scope any more: {note!r}")
    assert "/cron add" in note, f"the receipt does not name the unscoped alternative: {note!r}"


def test_cron_add_stays_unscoped_and_says_no_binding():
    """The control: /cron add is the DURABLE shape — no binding, no BOUND
    language. A note that leaked into it would misdescribe a healthy job."""
    app = _ryans(ready())
    said = []
    app._system = said.append
    app._handle_command("/cron add @daily check the build")
    assert app.jobs[0].owner_agent_id == "", "the unscoped path bound the job"
    assert app.jobs[0].owner_convo_id == "", "the unscoped path bound the conversation"
    assert not any("BOUND" in s for s in said), f"the unscoped add spoke of binding: {said!r}"


# --------------------------------------------------------------------------
# B2-2 — the bound drop speaks once the owner is provably stale
# --------------------------------------------------------------------------

def _sibling_seat(said, *, agent="seat-Y", convo="convo-Y"):
    """The t0495 `firing_seat` shape: enough app for `_fire_job`, no lease."""
    return SimpleNamespace(
        seat=SimpleNamespace(agent_id=agent), convo_id=convo, jobs=[],
        _chat_running=lambda: False, _pending_input=[], _system=said.append,
        _user_bubble=lambda *a, **k: None, _cli_tool_profile=None,
    )


def _bound(*, id="bound01", schedule="* * * * *", kind="cron", last_fired=None,
           created=None, next_run_at=None, interval=15,
           owner_agent="seat-X", owner_convo="convo-X"):
    job = scheduler.Job(prompt="p", schedule=schedule, id=id, kind=kind,
                        owner_agent_id=owner_agent, owner_convo_id=owner_convo)
    if last_fired is not None:
        job.last_fired_slot = last_fired
    if created is not None:
        job.created = created
    if next_run_at is not None:
        job.next_run_at = next_run_at
    if kind == "loop":
        job.interval_minutes = interval
    return job


def _fire(app, job, *, manual=False):
    app_mod.LiteTUI._fire_job(app, job, manual=manual)


def test_stale_bound_job_gets_one_line_per_episode_on_a_sibling():
    """The scoped 255e1ab1 shape at gate 1: owner dead for days, the sibling
    that drops it says so ONCE — and does not fire, and does not pause.
    B2-3: the note names the SEAT, because the seat is the scope; a legacy
    row's stored conversation id is provenance and must not appear."""
    said = []
    app = _sibling_seat(said)
    job = _bound(last_fired=(_now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"))
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    _fire(app, job)
    _fire(app, job)  # same episode: the second drop stays silent

    assert len(said) == 1, f"expected exactly one line per stale episode: {said!r}"
    line = said[0]
    for fragment in ("not run here", "seat-X", "3d"):
        assert fragment in line, f"the note does not say {fragment!r}: {line!r}"
    assert "convo-X" not in line, f"the note names the conversation scope that is gone: {line!r}"
    assert job.run_count == 0, "the guard was supposed to DROP the job, not fire it"
    assert job.enabled is True, "a NOTE is not a pause; the row must stay enabled"


def test_a_fresh_bound_job_drops_silently():
    """The healthy case: the owner seat is running and merely IS not this
    seat. Nothing to say — this is the noise the review warned about."""
    said = []
    app = _sibling_seat(said)
    job = _bound()  # created moments ago, never fired
    _fire(app, job)
    assert said == [], f"a healthy bound job produced a note: {said!r}"


def test_grace_holds_the_first_sighting():
    """Two-phase like the B1-2 heal: the first stale sighting records, the
    line waits out the grace window."""
    said = []
    app = _sibling_seat(said)
    job = _bound(last_fired=(_now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"))

    _fire(app, job)  # first sighting
    assert said == [], f"the first sighting spoke before the grace window: {said!r}"
    assert job.id in getattr(app, "_stale_bound_seen", {}), (
        "the first sighting was not recorded, so the grace can never expire")

    _fire(app, job)  # seconds later — still in grace
    assert said == [], f"a sighting inside the grace window spoke: {said!r}"


def test_a_returned_owner_clears_the_pending_note():
    """The false-note guard: a machine off over the weekend relaunches every
    seat together; the owner fires within a tick. A sibling holding a pending
    note must FORGET it, not announce a death that did not happen."""
    said = []
    app = _sibling_seat(said)
    job = _bound(last_fired=(_now() - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M"))
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    _fire(app, job)
    assert said == [], f"a fresh last_fired produced a note: {said!r}"
    assert job.id not in getattr(app, "_stale_bound_seen", {}), (
        "the pending note was not cleared once the row stopped being stale")


def test_period_scaling_protects_a_daily_job():
    """The bar scales with the schedule: a daily job's last fire is up to 24 h
    old while healthy, and 4x period (4 days) is the staleness bar — 3 days
    quiet is not death."""
    said = []
    app = _sibling_seat(said)
    job = _bound(schedule="@daily",
                 last_fired=(_now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"))
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    _fire(app, job)
    assert said == [], f"a 3-day-quiet daily job was called dead: {said!r}"


def test_a_never_fired_job_anchors_on_creation():
    """A bound job the owner never got to fire still answers: creation is the
    last proof of life. 5 days quiet on a daily schedule passes the 4-day
    bar, so with the grace elapsed the sibling says so."""
    said = []
    app = _sibling_seat(said)
    job = _bound(schedule="@daily",
                 created=(_now() - timedelta(days=5)).isoformat(timespec="seconds"))
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    _fire(app, job)
    assert len(said) == 1, f"the never-fired stale job was silent: {said!r}"
    assert "5d" in said[0], f"the note does not say how stale: {said[0]!r}"


def test_a_scoped_stale_loop_is_noted_not_paused():
    """The scoped loop shape dies at gate 1, before B1-2's heal at the loop
    guard ever sees it. The sibling NOTE is the deliverable; the pause stays
    the owner conversation's own business."""
    said = []
    app = _sibling_seat(said)
    job = _bound(kind="loop", schedule="@every 15m",
                 next_run_at=(_now() - timedelta(days=3)).isoformat(timespec="seconds"))
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    _fire(app, job)
    assert len(said) == 1 and "3d" in said[0], f"the scoped stale loop was silent: {said!r}"
    assert job.enabled is True, "the note paused the loop; only the owner's seat may"


def test_manual_fire_stays_silent_even_when_stale():
    """A manual fire is a person asking; the drop path for it is the
    in-lease recheck's business. The episode note is for scheduler drops."""
    said = []
    app = _sibling_seat(said)
    job = _bound(last_fired=(_now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"))
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    _fire(app, job, manual=True)
    assert said == [], f"a manual drop spoke: {said!r}"


def test_an_agent_only_binding_is_the_standard_shape_and_is_noted():
    """INVERTED by B2-3 (Ryan 2026-12-08: "Seat only"). This used to be
    `test_a_degenerate_binding_stays_silent`: an agent id without a
    conversation id was a degenerate row the fire path refused to name. The
    ruling made agent-only the STANDARD shape — schedule_self no longer
    stores a conversation at all — so a provably stale agent-only row gets
    the episode note, naming the seat. The full seat-only matrix lives in
    test_b2_3_seat_only.py."""
    said = []
    app = _sibling_seat(said)
    job = _bound(owner_convo="",
                 last_fired=(_now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"))
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    _fire(app, job)
    assert len(said) == 1, f"the stale agent-only row was silent: {said!r}"
    assert "seat-X" in said[0], f"the note does not name the seat: {said[0]!r}"