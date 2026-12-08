"""B2-3: seat-only binding. Ryan's ruling 2026-12-08 via sender: "Seat only."

schedule_self bound seat AND conversation (T0495), so a job died the moment
its conversation stopped even while the seat lived on — the review's B2
finding: "the tool that looks like the safe, scoped option is the one that
produces orphaned jobs." The ruling: schedule_self binds the job to the SEAT
(agent id) only. The job follows the seat into any later conversation and
dies only if the seat itself is gone.

The ruling left the existing-row choice to the builder ("say which"):
  * NEW schedule_self rows store the seat only — the conversation id is not
    written, because the field would look like a gate that no longer gates;
  * EXISTING rows carrying a stored owner_convo_id are honoured by IGNORING
    the stored id for firing — no migration-on-read rewrites user rows. The
    stored id stays provenance (where the job was created).

Loops keep their conversation ownership: goal_loop / /loop is a different
shape and the ruling is about schedule_self. The B2-1 receipt wording and
the B2-2 stale-bound note follow the new semantics (seat named, conversation
not).
"""
# ruff: noqa: F811 - imported pytest fixture is injected into same-named arguments

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from test_approval_relay_t1049b import _ryans, disposable_presence, wire  # noqa: F401
from test_schedule_self_t0495 import ready, request

from litetui import app as app_mod
from litetui import paths, scheduler


def _now():
    """The scheduler reads local wall time throughout; these tests match it."""
    return datetime.now()  # noqa: DTZ005 - scheduler local wall time


def _sibling_seat(said, *, agent="seat-Y", convo="convo-Y", jobs=None):
    """The t0495 `firing_seat` shape: enough app for `_fire_job`, no lease."""
    return SimpleNamespace(
        seat=SimpleNamespace(agent_id=agent), convo_id=convo,
        jobs=jobs if jobs is not None else [],
        _chat_running=lambda: False, _pending_input=[], _system=said.append,
        _user_bubble=lambda *a, **k: None, _cli_tool_profile=None,
    )


def _bound_job(*, owner_convo="old-convo", schedule="* * * * *", id="seatjob1"):
    return scheduler.Job(prompt="p", schedule=schedule, id=id,
                         owner_agent_id="seat-X", owner_convo_id=owner_convo)


@pytest.fixture
def delivered(monkeypatch):
    got = []
    monkeypatch.setattr(app_mod.hook_host, "start_prompt",
                        lambda a, item: got.append(item))
    return got


# --------------------------------------------------------------------------
# the ruling's two named behaviours
# --------------------------------------------------------------------------

@pytest.mark.parametrize("stored_convo", ["old-convo", ""],
                         ids=["legacy-both-ids", "agent-only"])
def test_a_seat_bound_job_fires_in_a_new_conversation_of_the_same_seat(
        delivered, stored_convo):
    """The job follows the seat into any later conversation. Both row shapes
    must fire: the legacy both-ids row (stored convo IGNORED — the builder's
    stated choice) and the new agent-only row."""
    job = _bound_job(owner_convo=stored_convo)
    app = _sibling_seat([], agent="seat-X", convo="brand-new-convo", jobs=[job])

    app_mod.LiteTUI._fire_job(app, job)

    assert job.run_count == 1, "a same-seat job in a new conversation was dropped"
    assert len(delivered) == 1, f"the turn was not delivered: {delivered!r}"
    assert delivered[0]["owner_agent_id"] == "seat-X"


def test_a_seat_bound_job_never_fires_in_another_seat(delivered):
    """The seat IS the gate now: a different agent id drops the occurrence —
    and a fresh row drops SILENTLY (the B2-2 note is for provably stale
    owners, not for the healthy other-seat case)."""
    said = []
    job = _bound_job()
    app = _sibling_seat(said, agent="seat-Z", convo="whatever", jobs=[job])

    app_mod.LiteTUI._fire_job(app, job)

    assert job.run_count == 0 and delivered == [], "another seat fired the job"
    assert said == [], f"a healthy other-seat drop announced: {said!r}"


def test_self_target_matches_is_seat_only():
    """The rule itself, as a unit: unscoped runs anywhere; a bound job runs
    in ANY conversation of its seat and never in another seat."""
    m = scheduler.self_target_matches
    assert m("seat-X", "old-convo", "seat-X", "new-convo") is True, (
        "the same seat in a new conversation was refused")
    assert m("seat-X", "", "seat-X", "") is True
    assert m("seat-X", "old-convo", "seat-Y", "any") is False, (
        "another seat was admitted")
    assert m("", "some-convo", "seat-Y", "any") is True, (
        "the unscoped legacy shape must still run anywhere")


# --------------------------------------------------------------------------
# the stated choices: new rows store the seat only; old rows ignore the id
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_schedule_self_stores_the_seat_only(wire):
    app = _ryans(ready())
    result = await app.cron.schedule_self(request())
    [job] = scheduler.load(paths.data_root())
    assert job.owner_agent_id == app.seat.agent_id
    assert job.owner_convo_id == "", (
        "a new schedule_self row stored a conversation binding the ruling "
        f"removed: {job.owner_convo_id!r}")
    note = result["binding"]
    assert app.seat.agent_id[:8] in note and "seat" in note.lower(), (
        f"the BOUND wording does not state the seat binding: {note!r}")
    assert app.convo_id[:8] not in note, (
        f"the wording still names the conversation as the bound scope: {note!r}")


def test_the_list_marker_names_the_seat_not_the_conversation():
    """The T1463 marker said "fires only in <agent>/<convo>". Under the
    ruling the conversation does not gate anything — naming it as the scope
    would misdescribe the row."""
    from _owned_seat import owned_app
    a = owned_app()
    said = []
    a._system = said.append
    a.jobs[:] = [_bound_job()]
    a._handle_command("/cron list")
    line = next(l for l in said[-1].splitlines() if "seatjob1" in l)
    assert "NOT THIS SEAT" in line and "seat-X" in line, f"the marker is wrong: {line!r}"
    assert "old-convo" not in line, f"the marker still names the conversation: {line!r}"


def test_a_stale_agent_only_row_is_noted_not_skipped():
    """The B2-2 note used to treat "agent id without conversation id" as a
    degenerate binding. Under the ruling that IS the standard shape — a
    provably stale one gets the episode note, naming the seat."""
    said = []
    app = _sibling_seat(said, agent="seat-Y")
    job = _bound_job(owner_convo="")
    job.last_fired_slot = (_now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    app._stale_bound_seen = {job.id: [_now() - timedelta(minutes=10), False]}

    app_mod.LiteTUI._fire_job(app, job)

    assert len(said) == 1, f"the stale agent-only row was silent: {said!r}"
    assert "seat-X" in said[0] and "3d" in said[0], f"the note is wrong: {said[0]!r}"
    assert "convo" not in said[0], (
        f"the note names a conversation that is not the scope: {said[0]!r}")