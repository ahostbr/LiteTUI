"""Cron jobs for LiteTUI: a prompt that arrives on its own.

Input -> do work -> output. A scheduled job is just an INPUT that nobody typed.
Everything downstream of it is the ordinary turn machinery, unchanged.

This module is deliberately pure -- no Textual, no app, no I/O beyond the job
file. That is what lets the whole of it be tested without a running terminal,
which is where every interesting bug in scheduling lives (boundaries, catch-up,
double-fire) and where a UI test would tell you nothing.

WHY A JOB IS ISOMORPHIC TO INBOX MAIL
-------------------------------------
Both are text that arrives without the human pressing Enter, and both must
become a real user turn WITHOUT cancelling work already in flight. app.py
already solved that for mail (`_deliver_inbox` holds mid-turn and flushes
after), so a job delivers down the same path instead of growing a second one.
The failure that discipline prevents is not theoretical: `_stream` and
`_compact` share `@work(exclusive=True, group="chat")`, so anything that starts
a turn from inside a turn CANCELS THE CALLER.

WHAT THIS DOES NOT DO
---------------------
Jobs fire only while LiteTUI is running. There is no OS-level registration, so
a job due at 03:00 with the app closed does not wake the machine. The store is
plain JSON with an explicit schema so a headless runner could consume it later
without a migration, but that runner does not exist yet -- see `due()` on how
missed occurrences are handled meanwhile.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from litetui import row_store
from litetui.tool_policy import INTERACTIVE, PROFILES

#: How often the app polls. Cron resolves to the minute, so anything under 60s
#: is enough; 20s keeps a job's fire within a third of a minute of its slot
#: without spinning.
TICK_SECONDS = 20

#: A job that has not fired for this long past its slot is STALE and skipped
#: rather than fired late. Sixty seconds = the width of one cron minute: fire
#: in the right minute or not at all.
LATE_TOLERANCE = timedelta(seconds=90)

JOBS_FILENAME = "jobs.json"

_FIELD_BOUNDS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
_FIELD_NAMES = ["minute", "hour", "day-of-month", "month", "day-of-week"]

_ALIASES = {
    "@hourly":  "0 * * * *",
    "@daily":   "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly":  "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly":  "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}


class CronError(ValueError):
    """A schedule that cannot be parsed.

    Raised with the offending FIELD named. "invalid cron expression" tells the
    person nothing about which of five fields to fix.
    """


def _parse_field(spec: str, index: int) -> set[int]:
    lo, hi = _FIELD_BOUNDS[index]
    name = _FIELD_NAMES[index]
    out: set[int] = set()

    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise CronError(f"{name}: empty value in {spec!r}")

        step = 1
        if "/" in part:
            part, _, step_s = part.partition("/")
            if not step_s.isdigit() or int(step_s) < 1:
                raise CronError(f"{name}: step must be a positive integer, got {step_s!r}")
            step = int(step_s)

        if part == "*":
            start, end = lo, hi
        elif "-" in part.lstrip("-"):
            a, _, b = part.partition("-")
            if not (a.isdigit() and b.isdigit()):
                raise CronError(f"{name}: range must be numbers, got {part!r}")
            start, end = int(a), int(b)
            if start > end:
                raise CronError(f"{name}: range {part!r} runs backwards")
        elif part.isdigit():
            start = end = int(part)
        else:
            raise CronError(f"{name}: cannot parse {part!r}")

        # Sunday is 0, and 7 is also Sunday by convention. Normalise before the
        # bounds check so `* * * * 7` is accepted rather than rejected as 7>6.
        if index == 4:
            start = 0 if start == 7 else start
            end = 0 if end == 7 else end
            if start > end:
                start, end = end, start

        if start < lo or end > hi:
            raise CronError(f"{name}: {part!r} outside {lo}-{hi}")

        out.update(range(start, end + 1, step))

    if not out:
        raise CronError(f"{name}: {spec!r} matches nothing")
    return out


@dataclass(frozen=True)
class Cron:
    """A parsed 5-field cron expression: minute hour day-of-month month day-of-week."""

    minute: frozenset[int]
    hour: frozenset[int]
    dom: frozenset[int]
    month: frozenset[int]
    dow: frozenset[int]
    source: str

    @classmethod
    def parse(cls, expr: str) -> "Cron":
        raw = expr.strip()
        expanded = _ALIASES.get(raw.lower(), raw)
        parts = expanded.split()
        if len(parts) != 5:
            raise CronError(
                f"expected 5 fields (minute hour day-of-month month day-of-week), "
                f"got {len(parts)} in {expr!r}"
            )
        sets = [_parse_field(p, i) for i, p in enumerate(parts)]
        return cls(
            minute=frozenset(sets[0]), hour=frozenset(sets[1]),
            dom=frozenset(sets[2]), month=frozenset(sets[3]),
            dow=frozenset(sets[4]), source=raw,
        )

    def matches(self, when: datetime) -> bool:
        """Standard cron day semantics.

        When BOTH day-of-month and day-of-week are restricted, cron ORs them --
        `0 0 13 * 5` is the 13th *or* any Friday, not Friday the 13th. This
        surprises everyone once; it is the documented behaviour and matching it
        matters more than matching intuition.
        """
        if when.minute not in self.minute or when.hour not in self.hour:
            return False
        return self.matches_date(when)

    def matches_date(self, when) -> bool:
        """True when the DAY qualifies, ignoring hour and minute.

        Split out so the calendar can ask "does this job run on the 14th?"
        without inventing a second copy of the day rules -- and the day rules
        are the surprising part, so a second copy would drift and only the
        calendar would be wrong.
        """
        if when.month not in self.month:
            return False

        dom_restricted = len(self.dom) < 31
        dow_restricted = len(self.dow) < 7
        dom_hit = when.day in self.dom
        dow_hit = (when.weekday() + 1) % 7 in self.dow  # Mon=0 -> cron Sun=0

        if dom_restricted and dow_restricted:
            return dom_hit or dow_hit
        return dom_hit and dow_hit

    def times_on(self, when, cap: int = 6) -> list[str]:
        """The HH:MM slots this job fires on that date, at most `cap` of them.

        `*/5 * * * *` is 288 fires a day; a calendar cell has room for two.
        The caller gets the first `cap` and the true total, so it can say
        "+282 more" rather than silently showing a fraction as the whole.
        """
        if not self.matches_date(when):
            return []
        return sorted(f"{h:02d}:{m:02d}" for h in self.hour for m in self.minute)[:cap]

    def count_on(self, when) -> int:
        """How many times this job fires on that date. 0 when it does not."""
        if not self.matches_date(when):
            return 0
        return len(self.hour) * len(self.minute)

    def next_after(self, when: datetime, limit_days: int = 400) -> datetime | None:
        """First matching minute strictly after `when`, or None within the limit.

        None is a real answer, not a failure: `0 0 30 2 *` (Feb 30th) never
        matches. Returning None lets the caller say so instead of looping.
        """
        probe = (when + timedelta(minutes=1)).replace(second=0, microsecond=0)
        horizon = when + timedelta(days=limit_days)
        while probe <= horizon:
            if self.matches(probe):
                return probe
            probe += timedelta(minutes=1)
        return None


@dataclass
class Job:
    """One scheduled prompt.

    `last_fired_slot` is the ISO minute a job last ran, and it is what makes
    the poll loop idempotent: ticking every 20s means a job's minute is visited
    about three times, and without a per-slot record it would fire on each.
    Storing the SLOT rather than a timestamp is the whole trick -- a timestamp
    would need a tolerance window to compare against, and that window is
    exactly the bug.
    """

    prompt: str
    schedule: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    enabled: bool = True
    new_conversation: bool = False
    last_fired_slot: str | None = None
    run_count: int = 0
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    label: str = ""
    #: 🔴 THE JOB'S AUTHORITY AGAIN (T1082), READ WHEN IT FIRES. Owner: "we need
    #: new settings to set this at the time u create the schedule". Every creation
    #: site records it through `seat_authority.schedule_level` (a /loop through
    #: `loop_level`), and `app._fire_job` runs the job at it or skips it
    #: (`seat_authority.withheld`). This supersedes T085's hardcoded autonomous, so
    #: this field was vestigial from T085 until T1082.
    #:
    #: The default is INTERACTIVE, not the old AUTONOMOUS, so a creation path that
    #: bypasses the helper fails narrow. Read it through `level_of`: a stored name
    #: that is no level (the removed "scheduled") runs interactive.
    tool_profile: str = INTERACTIVE
    #: ``cron`` keeps the historical path. ``loop`` is a fixed cadence owned
    #: by one conversation and is polled by the SAME monitor.
    kind: str = "cron"
    owner_convo_id: str = ""
    interval_minutes: int = 0
    next_run_at: str | None = None
    #: T0495: nonempty only for self-scheduled cron; BOTH identities must match.
    #: Legacy cron remains unscoped, and loops retain their conversation rule.
    owner_agent_id: str = ""
    #: A due self job seen while busy owes ONE fire at next idle, not a backlog.
    deferred_slot: str | None = None

    @classmethod
    def loop(
        cls,
        *,
        prompt: str,
        interval_minutes: int,
        owner_convo_id: str,
        tool_profile: str = INTERACTIVE,
        now: datetime | str | None = None,
    ) -> "Job":
        if interval_minutes < 1:
            raise ValueError("loop interval must be at least one minute")
        start = (
            datetime.fromisoformat(now)
            if isinstance(now, str)
            else (now or datetime.now())
        )
        return cls(
            prompt=prompt,
            schedule=f"@every {interval_minutes}m",
            kind="loop",
            owner_convo_id=owner_convo_id,
            interval_minutes=interval_minutes,
            next_run_at=(start + timedelta(minutes=interval_minutes)).isoformat(
                timespec="seconds"
            ),
            tool_profile=tool_profile,
        )

    def cron(self) -> Cron:
        return Cron.parse(self.schedule)

    def next_after(self, now: datetime) -> datetime | None:
        if self.kind == "loop":
            try:
                return datetime.fromisoformat(self.next_run_at or "")
            except ValueError:
                return None
        return self.cron().next_after(now)

    def describe(self) -> str:
        state = "on " if self.enabled else "off"
        name = self.label or self.prompt
        if len(name) > 46:
            name = name[:45] + "…"
        return f"{self.id}  {state}  {self.schedule:<16}  x{self.run_count:<4} {name}"


def level_of(value) -> str:
    """A recorded level as a level (T1082, ruling R2). A stored name that is no level
    (the removed "scheduled", or a hand edit) runs INTERACTIVE, the landing the chat
    setting gets (settings._selectable_profile). Mapped on every read, never rewritten
    on load, the same way that setting migrates."""
    return value if value in PROFILES else INTERACTIVE


def self_target_matches(owner_agent_id, owner_convo_id, agent_id, convo_id) -> bool:
    """Unscoped legacy jobs run anywhere; a bound job runs in ANY conversation
    of its seat — SEAT ONLY (B2-3, Ryan 2026-12-08: "Seat only"). The job
    follows the seat into any later conversation and dies only if the seat
    itself is gone.

    The conversation parameters are kept for the call sites' shape and are
    deliberately NOT consulted: a stored owner_convo_id is provenance (where
    the job was created), not a gate. Existing rows are honoured by ignoring
    it — no migration-on-read rewrites user rows. LOOPS are unaffected: they
    carry no owner_agent_id (the unscoped term) and their conversation
    ownership lives in the loop guard and `prepare_fire`, not here.

    Shared-file readers must check before taking the scheduler lease, again
    on its current disk row, and at delivery (including a manual fire).
    """
    return not owner_agent_id or owner_agent_id == agent_id


def slot_of(when: datetime) -> str:
    """The minute a moment belongs to, as a stable key."""
    return when.strftime("%Y-%m-%dT%H:%M")


def prepare_fire(job: Job, active_convo_id: str, now: datetime) -> str | None:
    """Advance a loop or return the reason it must pause.

    Cron jobs need no preparation. Keeping the ownership decision here leaves
    app.py as the delivery adapter instead of making the god object own loop
    policy.
    """
    if job.kind != "loop":
        return None
    if job.owner_convo_id and job.owner_convo_id != active_convo_id:
        job.enabled = False
        return (
            f"/loop {job.id} paused: owner conversation "
            f"{job.owner_convo_id[:8]} is not active"
        )
    job.next_run_at = (
        now + timedelta(minutes=max(1, job.interval_minutes))
    ).isoformat(timespec="seconds")
    return None


# ---------------------------------------------------------------------------
# B1: the stale-loop policy — ONE definition, two consumers.
#
# The loop guard in `_fire_job` drops a loop owned by another conversation at a
# bare `return`, and `prepare_fire` — the path that would pause and announce —
# runs after that guard. B1-2 lets a sibling heal a provably stale row there;
# B1-3 flags the same shape in `/cron list` so it is visible even while no seat
# is ticking. Both ask the question below, and only this question.
# ---------------------------------------------------------------------------

#: How far past `next_run_at` a loop must be to be called stale. Ticks are 20 s,
#: a closed app fires nothing (`due` never wakes to an overdue slot), and a
#: restarted owner fires within one tick — so more than a day overdue is not a
#: gap any honest machine state explains. The floor also scales with the
#: interval (`STALE_LOOP_FACTOR`) so a legitimately slow loop is never called
#: dead between its own fires: a 3-day loop's bar is 12 days, not 24 hours.
STALE_LOOP_FLOOR = timedelta(hours=24)
STALE_LOOP_FACTOR = 4

#: B1-2: a sibling records the FIRST sighting of a stale row and pauses only if
#: it is STILL stale this much later. A machine that was off over the weekend
#: relaunches every seat together; a live owner fires within a tick and the row
#: stops being stale before the grace expires, so the first seat to tick cannot
#: pause a loop its owner merely has not run yet.
STALE_LOOP_GRACE = timedelta(minutes=5)


def loop_stale_age(job, now: datetime) -> timedelta | None:
    """How far past `next_run_at` this loop is, when that counts as stale.

    None when the job is not a loop, its `next_run_at` cannot be read, or the
    overdue is within the threshold. A fresh overdue loop is one whose owner
    may simply be busy (or the machine was off) — it is not evidence of death,
    and neither consumer may act on it.
    """
    if getattr(job, "kind", "") != "loop":
        return None
    try:
        nxt = datetime.fromisoformat(job.next_run_at or "")
    except (TypeError, ValueError):
        return None
    age = now - nxt
    interval = max(0, int(getattr(job, "interval_minutes", 0) or 0))
    threshold = max(STALE_LOOP_FLOOR,
                    timedelta(minutes=interval * STALE_LOOP_FACTOR))
    return age if age > threshold else None


def stale_span(age: timedelta) -> str:
    """A compact span for announcements and list markers ("51d", "26h", "40m")."""
    if age.days >= 1:
        return f"{age.days}d"
    total_min = int(age.total_seconds() // 60)
    if total_min >= 60:
        return f"{total_min // 60}h"
    return f"{total_min}m"


def bound_job_stale_age(job, now: datetime) -> timedelta | None:
    """B2-2: how far past this BOUND job's last proof of life, when that
    counts as stale. The scoped shape of B1's question.

    Loops answer from `next_run_at` — B1-2's policy, unchanged. A bound cron
    answers from its last fired slot, or its creation when it never fired,
    with the expected period measured AT that point: the bar is
    `max(STALE_LOOP_FLOOR, 4 x period)`, the same conservatism as the loop
    heal, so a daily job's bar is 4 days and a yearly job's is effectively
    never — a weekend gap or a slow schedule is never mistaken for death.
    None = not evidence of death (not bound-shaped, unreadable, or fresh).
    """
    if getattr(job, "kind", "") == "loop":
        return loop_stale_age(job, now)
    anchor: datetime | None = None
    if getattr(job, "last_fired_slot", None):
        try:
            # slot_of's format is local wall time by construction; comparing
            # it against another local reading is the whole job.
            anchor = datetime.strptime(  # noqa: DTZ007 - scheduler local wall time
                job.last_fired_slot, "%Y-%m-%dT%H:%M")
        except (TypeError, ValueError):
            return None
    elif getattr(job, "created", None):
        try:
            anchor = datetime.fromisoformat(job.created)
        except (TypeError, ValueError):
            return None
    if anchor is None:
        return None
    age = now - anchor
    if age <= STALE_LOOP_FLOOR:
        return None  # fresh: the owner may simply be between fires
    try:
        cron = job.cron()
        nxt = cron.next_after(anchor)
        if nxt is None:
            period = timedelta(0)  # a schedule that never matches: /cron list says BROKEN
        else:
            # The CADENCE between two consecutive matches after the anchor —
            # NOT (nxt - anchor), which measures from wherever the last fire
            # happened to land (a manual stamp at 10:00 on a midnight job
            # would claim a 14 h cadence and call a 3-day-quiet daily job
            # dead at a 56 h bar).
            after = cron.next_after(nxt)
            period = (after - nxt) if after else (nxt - anchor)
    except CronError:
        return None  # a BROKEN schedule is the list's business, not a death proof
    return age if age > max(STALE_LOOP_FLOOR, period * STALE_LOOP_FACTOR) else None


def due(jobs: list[Job], now: datetime) -> list[Job]:
    """Jobs that should fire for the minute containing `now`.

    Only the CURRENT minute is considered. A job whose slot passed while the
    app was closed is NOT fired on startup: waking to a burst of overdue
    prompts is worse than missing them, because the burst arrives with no
    indication that it is late and the model answers all of it as if it were
    now. `LATE_TOLERANCE` keeps a tick that drifts slightly still counting as
    on-time for its slot.
    """
    ready = []
    for job in jobs:
        if not job.enabled:
            continue
        if job.kind == "loop":
            try:
                next_run = datetime.fromisoformat(job.next_run_at or "")
            except ValueError:
                continue
            if now >= next_run and job.last_fired_slot != slot_of(now):
                ready.append(job)
            continue
        try:
            cron = job.cron()
        except CronError:
            continue  # a malformed schedule never fires; /cron list shows it
        if job.owner_agent_id and job.deferred_slot and job.last_fired_slot != slot_of(now):
            ready.append(job)
            continue  # one owed fire, even after the original cron minute passed
        slot = now.replace(second=0, microsecond=0)
        if not cron.matches(slot):
            continue
        if job.last_fired_slot == slot_of(slot):
            continue  # already fired this minute
        if now - slot > LATE_TOLERANCE:
            continue
        ready.append(job)
    return ready


def jobs_path(root: Path) -> Path:
    return Path(root) / JOBS_FILENAME


def load(root: Path) -> list[Job]:
    """Read the job file. A missing or unreadable file is an empty list.

    A corrupt job file must not stop the app from starting -- the scheduler is
    a convenience and the chat is the product.
    """
    path = jobs_path(root)
    out = []
    kept: list[dict] = []
    for item in row_store.rows_on_disk(path):
        if "prompt" not in item or "schedule" not in item:
            continue
        known = {k: v for k, v in item.items() if k in Job.__dataclass_fields__}
        try:
            out.append(Job(**known))
        except TypeError:
            continue
        kept.append(item)
    # ⚠️ THE ROWS WE KEPT, NOT EVERYTHING ON DISK. A row this loader skipped is
    # one we do not hold, and a baseline that claimed it would make the next
    # save read it as something we DELETED and erase it. Same reasoning as
    # `tasks.load`; the failure is silent in both.
    row_store.rebaseline(path, kept)
    return out


def save(jobs: list[Job], root: Path) -> None:
    """Persist through `row_store`: re-read, apply OUR delta, replace atomically.

    🔴 A WHOLE-FILE WRITE LOSES THE OTHER INSTANCE'S EDITS (T689). Both windows
    hold this list from boot and rewrite the file entire, so the second to save
    erases whatever the first added. `row_store` diffs against what THIS
    process last held instead.

    ⬜ AND THIS FILE IS THE HALF `background-tasks.json` CANNOT EXERCISE: it has
    three real deletion paths (`cron.py` `/cron rm`, `goal_loop.remove_loop`,
    the rpc `jobs.delete`). Under a merge-by-id the instance that did NOT
    delete a job would hand it back from memory on its next save. Under a
    delta a removal is an entry, so it applies once and stays applied — which
    is why the helper takes a baseline rather than being a smarter `save`.

    The atomic write is unchanged in kind and now lives in `row_store.write`:
    temp file in the SAME directory then `os.replace`, never opening the real
    path for writing, because that truncates at open and puts any failure
    between the destructive step and the constructive one.
    """
    row_store.write(
        jobs_path(root),
        [asdict(j) for j in jobs],
        prefix=".jobs-",
        ensure_ascii=False,
    )


def refresh(jobs: list[Job], root: Path) -> None:
    """Observe shared edits before a tick, retaining live Job object identities."""
    previous = {job.id: job for job in jobs}
    current = []
    for fresh in load(root):
        held = previous.get(fresh.id, fresh)
        for name in Job.__dataclass_fields__:
            setattr(held, name, getattr(fresh, name))
        current.append(held)
    jobs[:] = current
