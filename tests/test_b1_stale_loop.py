"""B1 proposals 2 and 3: the stale loop must stop sitting dead and enabled.

B1-2 — the loop guard in `_fire_job` drops a loop whose `owner_convo_id` is
another conversation at a bare `return`. `prepare_fire`, which would pause it
and say so, runs inside `_fire_job_owned`, AFTER that guard — so the
self-healing path exists and is never reached. Job `255e1ab1` sat 51 days
overdue and enabled that way (measured live 2026-12-07).

The heal is deliberately two-phase and conservative:

  * a loop is STALE only when it is past `next_run_at` by more than
    `max(STALE_LOOP_FLOOR, 4 x interval)` — the interval scaling keeps a
    legitimately slow loop from being called dead between its own fires;
  * a sibling records the FIRST sighting of a stale row and pauses only if it
    is STILL stale `STALE_LOOP_GRACE` later. A machine that was off over the
    weekend relaunches every seat together; a live owner fires within a tick
    and the row stops being stale before the grace expires, so the first seat
    to tick cannot pause a loop its owner merely has not run yet.

A FRESH overdue loop at the guard stays a silent drop — "a sibling must not
pause the owning conversation's loop" is still the invariant for a live owner.

B1-3 — `/cron list` flags an enabled loop whose `next_run_at` is stale on its
own, independent of ownership, so the shape is visible even while no seat is
ticking (and a heal requires a tick).

Pattern follows `test_cron_wiring.py`: the REAL dispatcher, a REAL app, the
job store redirected away from the live checkout.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from _owned_seat import owned_app

from litetui import paths
from litetui import scheduler as sched_mod

OWNER = "ffffffff-eeee-dddd-cccc-bbbbaaaaaaaaaa"  # a conversation nobody runs


def _now():
    """The scheduler reads local wall time throughout; these tests match it."""
    return datetime.now()  # noqa: DTZ005 - scheduler local wall time


@pytest.fixture(autouse=True)
def _never_write_the_live_jobs_file(tmp_path, monkeypatch):
    """Redirect the job store away from the repo (same rule as test_cron_wiring)."""
    monkeypatch.setattr(paths, "ROOT", tmp_path)


def make_app():
    a = owned_app()
    a.available_models = ["a-model"]
    a.model_id = "a-model"
    a._connect = lambda: None
    a._fetch_ctx_window = lambda: None
    a.jobs[:] = []
    return a


def _run(coro):
    return asyncio.run(coro)


def _stale_loop(*, id="stale01", interval=15, overdue=timedelta(days=3),
                enabled=True, owner=OWNER, next_run_at=None):
    if next_run_at is None:
        next_run_at = (_now() - overdue).isoformat(timespec="seconds")
    return sched_mod.Job(
        prompt="stale loop", schedule=f"@every {interval}m", id=id,
        kind="loop", interval_minutes=interval, next_run_at=next_run_at,
        owner_convo_id=owner, enabled=enabled,
    )


def _seed_disk(a, jobs):
    """Put the rows on disk exactly as the fire path reads them."""
    a.jobs[:] = jobs
    sched_mod.save(jobs, paths.data_root())


def _disk_jobs():
    return {j.id: j for j in sched_mod.load(paths.data_root())}


def _said(said):
    """The job-related announcements only. owned_app's startup path emits a
    thinking-level line for the fake model (app.py:6578); it is not this
    file's subject and must not mask its assertions."""
    return [s for s in said if "launch prompt blocked" not in s]


# --------------------------------------------------------------------------
# B1-2 — the sibling heal at the loop guard
# --------------------------------------------------------------------------

def test_a_stale_loop_is_paused_on_disk_and_announced():
    """The 255e1ab1 shape, healed: stale past the grace window, the sibling
    that drops it at the guard pauses the DISK row and says so — the shape
    `prepare_fire` would have used had the guard not pre-empted it."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    job = _stale_loop()
    _seed_disk(a, [job])
    # Grace already elapsed: the sibling saw this row stale 10 minutes ago.
    a._stale_loop_pending = {job.id: _now() - timedelta(minutes=10)}

    async def body():
        async with a.run_test():
            a._fire_job(job)
    _run(body())

    disk = _disk_jobs()[job.id]
    assert disk.enabled is False, (
        f"the stale loop was left enabled on disk: {disk!r}")
    assert job.enabled is False, "the in-memory row disagrees with the paused disk row"
    assert job.run_count == 0, "the guard was supposed to DROP the job, not fire it"
    assert any("paused" in s and OWNER[:8] in s for s in said), (
        f"the heal was not announced, or the announcement does not name the "
        f"owner conversation: {said!r}")


def test_first_sighting_of_a_stale_loop_only_records_the_grace():
    """One sibling tick must not pause anything: the owner may relaunch
    any moment. The first sighting records; the pause waits for the grace."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    job = _stale_loop()
    _seed_disk(a, [job])

    async def body():
        async with a.run_test():
            a._fire_job(job)   # first sighting
            assert _disk_jobs()[job.id].enabled is True, (
                "the first sighting paused the loop with no grace window")
            a._fire_job(job)   # second sighting, seconds later — still in grace
    _run(body())

    assert _disk_jobs()[job.id].enabled is True, (
        "a loop stale for one tick was paused; the grace window did not hold")
    assert _said(said) == [], f"a sighting inside the grace window announced: {said!r}"
    assert job.id in getattr(a, "_stale_loop_pending", {}), (
        "the first sighting was not recorded, so the grace can never expire")


def test_an_owner_that_returns_clears_the_pending_heal():
    """The false-pause guard. A machine off over the weekend relaunches every
    seat together; the owner fires within a tick and the row stops being
    stale. A sibling holding a pending heal must FORGET it, not pause the
    loop the owner just proved alive."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    # Overdue by 5 minutes on a 15-minute loop: past the slot, nowhere near
    # stale (threshold = max(24h, 4x15m) = 24h).
    job = _stale_loop(overdue=timedelta(minutes=5))
    _seed_disk(a, [job])
    a._stale_loop_pending = {job.id: _now() - timedelta(minutes=10)}

    async def body():
        async with a.run_test():
            a._fire_job(job)
    _run(body())

    assert _disk_jobs()[job.id].enabled is True, (
        "a fresh overdue loop was paused by a sibling")
    assert _said(said) == [], f"a fresh loop produced an announcement: {said!r}"
    assert job.id not in getattr(a, "_stale_loop_pending", {}), (
        "the pending heal was not cleared once the row stopped being stale")


def test_a_disabled_stale_loop_is_not_healed():
    """Already off: nothing to self-heal, and an announcement would be noise."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    job = _stale_loop(enabled=False)
    _seed_disk(a, [job])
    a._stale_loop_pending = {job.id: _now() - timedelta(minutes=10)}

    async def body():
        async with a.run_test():
            a._fire_job(job)
    _run(body())

    assert _said(said) == [], f"an already-disabled loop was announced: {said!r}"
    assert _disk_jobs()[job.id].enabled is False, "the disabled row was touched"


def test_a_slow_interval_loop_is_not_stale_between_its_own_fires():
    """The interval scaling. A 3-day loop is legitimately up to 3 days past
    `next_run_at` while healthy; 4x interval (12 days) is its staleness bar,
    not the 24 h floor."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    job = _stale_loop(interval=4320, overdue=timedelta(days=3))
    _seed_disk(a, [job])
    a._stale_loop_pending = {job.id: _now() - timedelta(minutes=10)}

    async def body():
        async with a.run_test():
            a._fire_job(job)
    _run(body())

    assert _disk_jobs()[job.id].enabled is True, (
        "a healthy slow loop was called dead between its own fires")
    assert _said(said) == [], f"the slow-loop false positive announced: {said!r}"


def test_an_unreadable_next_run_at_is_not_healed():
    """A corrupt timestamp is a data problem, not evidence of a dead owner.
    The sibling must not guess; `/cron list` shows the schedule as-is."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    job = _stale_loop(next_run_at="not-a-date")
    _seed_disk(a, [job])
    a._stale_loop_pending = {job.id: _now() - timedelta(minutes=10)}

    async def body():
        async with a.run_test():
            a._fire_job(job)
    _run(body())

    assert _disk_jobs()[job.id].enabled is True, (
        "an unreadable row was paused on a guess")
    assert _said(said) == [], f"the unreadable row announced: {said!r}"


def test_a_failed_save_does_not_claim_the_pause(monkeypatch):
    """The row must not be reported paused when the pause never reached disk.
    Same honesty rule as `_fire_job_owned`'s stamp rollback."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    job = _stale_loop()
    _seed_disk(a, [job])
    a._stale_loop_pending = {job.id: _now() - timedelta(minutes=10)}

    def boom(*_a, **_k):
        raise OSError("disk on fire")
    monkeypatch.setattr(sched_mod, "save", boom)

    async def body():
        async with a.run_test():
            a._fire_job(job)
    _run(body())

    assert _disk_jobs()[job.id].enabled is True, (
        "the disk row changed although the save failed")
    assert any("not" in s and "saved" in s for s in said), (
        f"the failure was not reported honestly: {said!r}")


# --------------------------------------------------------------------------
# B1-3 — /cron list next_run_at sanity
# --------------------------------------------------------------------------

def test_list_flags_a_stale_enabled_loop_on_its_own():
    """51 days past `next_run_at` and still enabled is flagged INDEPENDENT of
    ownership: the T1463 markers say WHO cannot run it; this says it is dead
    even somewhere else. A seat that never ticks (no scheduler lease won
    here) still sees the shape."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    a.jobs[:] = [
        _stale_loop(id="eeee0001", overdue=timedelta(days=51)),
        _stale_loop(id="eeee0002", next_run_at=(_now() + timedelta(minutes=10))
                    .isoformat(timespec="seconds")),
    ]

    a._handle_command("/cron list")
    out = said[-1]

    stale = next(line for line in out.splitlines() if "eeee0001" in line)
    fresh = next(line for line in out.splitlines() if "eeee0002" in line)
    assert "STALE" in stale, f"the stale loop was listed as healthy: {out!r}"
    assert "51d" in stale, f"the flag does not say how stale: {stale!r}"
    assert "STALE" not in fresh, f"a loop due in 10 minutes was flagged: {fresh!r}"


def test_list_does_not_flag_a_disabled_stale_loop():
    """`off` already reads as dead. The flag exists for rows that still claim
    to be armed."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    a.jobs[:] = [_stale_loop(id="eeee0003", enabled=False)]

    a._handle_command("/cron list")
    out = said[-1]

    line = next(line for line in out.splitlines() if "eeee0003" in line)
    assert "STALE" not in line, f"an already-off loop was flagged: {line!r}"


def test_list_stale_flag_and_ownership_marker_coexist():
    """The two findings are different facts about the same row: this seat
    cannot run it AND it is dead everywhere. Both must be visible."""
    said = []
    a = make_app()
    a._system = lambda t: said.append(t)
    a.jobs[:] = [_stale_loop(id="eeee0004", overdue=timedelta(days=2))]

    a._handle_command("/cron list")
    line = next(l for l in said[-1].splitlines() if "eeee0004" in l)
    assert "NOT THIS SEAT" in line, f"the ownership marker vanished: {line!r}"
    assert "STALE" in line, f"the staleness flag is missing: {line!r}"